"""Continuous low-latency preview source for main-stream overlay output."""
from __future__ import annotations

import subprocess
import threading
import time

import numpy as np

from .ffmpeg_log import FfmpegLogCapture


def _probe_size(uri: str) -> tuple[int, int]:
    try:
        output = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=p=0", uri,
        ], timeout=12).decode("ascii", "ignore").strip()
        width, height = output.split(",", 1)[:2]
        width_i, height_i = int(width), int(height)
        if width_i > 0 and height_i > 0:
            return width_i, height_i
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 0, 0


class ContinuousVideoSource:
    """Decode one display stream continuously and hand frames to a sink."""

    def __init__(self, source_id: str, uri: str, *, fps: float = 15.0,
                 max_width: int = 0, max_height: int = 1080,
                 source_width: int = 0, source_height: int = 0,
                 loop: bool = True):
        self.source_id = source_id
        self.uri = uri
        self.fps = max(1.0, min(30.0, float(fps)))
        self.max_width = max(0, int(max_width))
        self.max_height = max(0, int(max_height))
        self.source_width = max(0, int(source_width))
        self.source_height = max(0, int(source_height))
        self.loop = bool(loop)
        self.width = self.source_width
        self.height = self.source_height
        self._sink = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._state = "init"
        self._reconnects = 0
        self._last_frame_at = 0.0
        self._frame_times: list[float] = []
        self._last_frame_ms = 0.0
        self._ffmpeg_log = FfmpegLogCapture(f"continuous:{source_id}")

    def set_frame_sink(self, sink) -> None:
        self._sink = sink

    def _target_size(self) -> tuple[int, int]:
        if not self.source_width or not self.source_height:
            self.source_width, self.source_height = _probe_size(self.uri)
        width = self.source_width or 704
        height = self.source_height or 576
        scales = [1.0]
        if self.max_width > 0:
            scales.append(self.max_width / width)
        if self.max_height > 0:
            scales.append(self.max_height / height)
        scale = min(scales)
        return max(1, int(round(width * scale))), max(
            1, int(round(height * scale)))

    def _command(self) -> list[str]:
        width, height = self._target_size()
        self.width, self.height = width, height
        low_latency = self.uri.lower().startswith(("rtsp://", "rtsps://"))
        cmd = ["ffmpeg", "-nostdin", "-v", "error"]
        if low_latency:
            cmd += [
                "-threads", "1", "-filter_threads", "1",
                "-fflags", "nobuffer+discardcorrupt", "-flags", "low_delay",
                "-probesize", "32768", "-analyzeduration", "0",
                "-fpsprobesize", "0", "-max_delay", "0",
                "-reorder_queue_size", "0", "-rtsp_transport", "tcp",
                "-timeout", "5000000",
            ]
        elif self.loop:
            cmd += ["-stream_loop", "-1", "-re"]
        cmd += [
            "-i", self.uri, "-an",
            "-vf", (
                f"fps={self.fps:g},"
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
            ),
            "-fps_mode", "passthrough",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        return cmd

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._state = "starting"
        self._thread = threading.Thread(
            target=self._run, daemon=True,
            name=f"continuous-preview-{self.source_id}")
        self._thread.start()

    def _run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            try:
                cmd = self._command()
                width, height = self.width, self.height
                self._proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    bufsize=0)
                self._ffmpeg_log.attach(self._proc)
                self._state = "starting"
                frame_bytes = width * height * 3
                frame = bytearray()
                while not self._stop.is_set():
                    remain = frame_bytes - len(frame)
                    chunk = (
                        self._proc.stdout.read(remain)
                        if self._proc.stdout is not None and remain > 0 else b"")
                    if not chunk:
                        break
                    frame.extend(chunk)
                    if len(frame) != frame_bytes:
                        continue
                    raw = bytes(frame)
                    frame.clear()
                    started = time.perf_counter()
                    image = np.frombuffer(
                        raw, dtype=np.uint8).reshape(height, width, 3)
                    if self._sink is not None:
                        try:
                            self._sink(image)
                        except Exception:
                            pass
                    now = time.monotonic()
                    self._last_frame_at = now
                    self._last_frame_ms = (
                        time.perf_counter() - started) * 1000.0
                    self._frame_times = [
                        item for item in self._frame_times
                        if now - item <= 5.0
                    ]
                    self._frame_times.append(now)
                    self._state = "ok"
                    attempt = 0
            except (OSError, ValueError):
                self._state = "error"
            finally:
                proc = self._proc
                self._proc = None
                if proc is not None:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    self._ffmpeg_log.close(proc)
            if self._stop.is_set():
                break
            self._state = "reconnecting"
            self._reconnects += 1
            delay = min(10.0, float(2 ** min(attempt, 3)))
            attempt += 1
            self._stop.wait(delay)

    def status(self) -> dict:
        now = time.monotonic()
        fps = 0.0
        if len(self._frame_times) >= 2:
            span = self._frame_times[-1] - self._frame_times[0]
            fps = ((len(self._frame_times) - 1) / span) if span > 0 else 0.0
        age_ms = (
            max(0.0, (now - self._last_frame_at) * 1000.0)
            if self._last_frame_at else None)
        state = self._state
        if state == "ok" and age_ms is not None and age_ms > 5000:
            state = "stalled"
        return {
            "enabled": True,
            "state": state,
            "fps": round(fps, 2) if state == "ok" else 0.0,
            "target_fps": self.fps,
            "width": self.width,
            "height": self.height,
            "frame_age_ms": round(age_ms, 1) if age_ms is not None else None,
            "overlay_ms": round(self._last_frame_ms, 1),
            "reconnects": self._reconnects,
            "ffmpeg_log": self._ffmpeg_log.snapshot(),
        }

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._state = "stopped"
