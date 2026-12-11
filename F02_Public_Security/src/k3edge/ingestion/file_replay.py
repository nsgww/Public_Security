"""录像文件回放源（ffmpeg 子进程解码，RGB24 管道）。

边界：与 FrameSource 接口一致；用于"回放验证"流程（需求 3.3）。
时间戳按文件帧率重建（不跟墙钟），事件与片段可重复复现。
"""
from __future__ import annotations

import queue
import subprocess
import threading
import time

import numpy as np

from ..domain import Frame
from .base import FrameSource
from .ffmpeg_log import FfmpegLogCapture
from .file_proxy import prepare_playback_video


def _probe(uri: str) -> tuple[int, int, float]:
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,avg_frame_rate",
        "-of", "csv=p=0", uri,
    ], timeout=15).decode().strip()
    parts = out.split(",")
    w, h = int(parts[0]), int(parts[1])
    rate = parts[2] if len(parts) > 2 else "0/0"
    try:
        num, den = rate.split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return w, h, fps


def _fit_size(width: int, height: int, req_width: int = 0,
              req_height: int = 0) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return 0, 0
    target_w = req_width if req_width > 0 else width
    target_h = req_height if req_height > 0 else height
    scale = min(1.0, 704.0 / max(1, target_w), 704.0 / max(1, target_h))
    fitted_w = max(1, min(704, int(round(target_w * scale))))
    fitted_h = max(1, min(704, int(round(target_h * scale))))
    return fitted_w, fitted_h


class FileReplaySource(FrameSource):
    def __init__(self, source_id: str, uri: str, width: int = 0, height: int = 0,
                 fps: float = 10, loop: bool = False):
        self.source_id = source_id
        self.uri = uri
        self.req_width, self.req_height = int(width), int(height)
        self.fps = float(fps) if fps else 10.0
        self.loop = loop
        self.width, self.height = self.req_width, self.req_height
        self._proc: subprocess.Popen | None = None
        self._t0 = 0.0
        self._state = "init"
        self._read_times: list[float] = []
        self._frame_sink = None
        self._reader: threading.Thread | None = None
        self._q: queue.Queue = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._eof = threading.Event()
        self._seq = 0
        self._dropped = 0
        self._last_frame_at = 0.0
        self._ffmpeg_log = FfmpegLogCapture(f"file:{source_id}")
        self.can_retry = bool(loop)

    def set_frame_sink(self, callback) -> None:
        """Register a low-latency raw-frame consumer for live preview."""
        self._frame_sink = callback

    def open(self) -> None:
        self._stop.clear()
        self.uri, proxy = prepare_playback_video(
            self.uri, fps=self.fps or 10.0)
        pw, ph, pfps = _probe(self.uri)
        self.width, self.height = _fit_size(
            pw, ph, self.req_width, self.req_height)
        if not self.fps:
            self.fps = pfps or 10.0
        self._spawn()
        self._state = "starting"
        print(f"[file] {self.source_id} {self.uri} "
              f"{self.width}x{self.height} @ {self.fps:g}fps")
        if proxy.get("proxy"):
            print(
                f"[file] playback proxy "
                f"{'cached' if proxy.get('cached') else 'created'}: "
                f"{self.uri}")

    def _spawn(self) -> None:
        if self._stop.is_set():
            return
        self._eof.clear()
        self._q = queue.Queue(maxsize=1)
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
            "-filter_threads", "1", "-fflags", "nobuffer+discardcorrupt",
            "-flags", "low_delay", "-stream_loop", "-1" if self.loop else "0",
            "-re", "-i", self.uri,
        ]
        vf = [f"fps={self.fps:g}"]
        if self.width and self.height:
            vf.append(
                f"scale={self.width}:{self.height}:"
                f"force_original_aspect_ratio=decrease,"
                f"pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:color=black")
        cmd += ["-vf", ",".join(vf), "-an", "-f", "rawvideo",
                "-pix_fmt", "rgb24", "-"]
        self._t0 = time.time()
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)
        self._ffmpeg_log.attach(self._proc)
        self._reader = threading.Thread(
            target=self._reader_loop, args=(self._proc, self._q),
            daemon=True, name=f"file-{self.source_id}")
        self._reader.start()
        self._seq = 0
        self._state = "starting"
        self._last_frame_at = time.monotonic()

    def _reader_loop(self, proc: subprocess.Popen,
                     q: queue.Queue) -> None:
        n = self.width * self.height * 3
        frame = bytearray()
        while not self._stop.is_set():
            remain = n - len(frame)
            try:
                chunk = (proc.stdout.read(remain)
                         if proc.stdout is not None and remain > 0 else b"")
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                break
            frame.extend(chunk)
            if len(frame) != n:
                continue
            data = bytes(frame)
            frame.clear()
            seq = self._seq
            self._seq += 1
            self._last_frame_at = time.monotonic()
            self._state = "ok"
            if self._frame_sink is not None:
                try:
                    self._frame_sink(data, self.width, self.height)
                except Exception:
                    pass
            self._publish(q, (data, seq, self._t0 + seq / self.fps))
        self._eof.set()

    def _publish(self, q: queue.Queue, item) -> None:
        while not self._stop.is_set():
            try:
                q.put_nowait(item)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                    self._dropped += 1
                except queue.Empty:
                    pass

    def read(self) -> Frame | None:
        if self._stop.is_set():
            return None
        if self._proc is None:
            self._spawn()
            if self._proc is None:
                self._state = "error"
                return None
        deadline = time.monotonic() + 15.0
        while not self._stop.is_set():
            try:
                data, seq, ts = self._q.get(timeout=0.25)
                break
            except queue.Empty:
                if self._eof.is_set() or (
                        self._proc is not None
                        and self._proc.poll() is not None):
                    self._close_proc()
                    if self.loop:
                        self._spawn()
                    else:
                        self._state = "exhausted"
                    return None
                if time.monotonic() >= deadline:
                    self._close_proc()
                    self._state = "reconnecting"
                    if self.loop:
                        self._spawn()
                    return None
        else:
            return None
        if not data:
            self._state = "exhausted"
            return None
        self._last_frame_at = time.monotonic()
        self._state = "ok"
        frame = Frame(seq=seq, ts=ts, mono=max(0.0, ts - self._t0),
                      image=np.frombuffer(data, dtype=np.uint8).reshape(
                          self.height, self.width, 3),
                      source_id=self.source_id, width=self.width,
                      height=self.height)
        now = time.monotonic()
        self._read_times = [t for t in self._read_times if now - t <= 5.0]
        self._read_times.append(now)
        return frame

    def status(self) -> dict:
        now = time.monotonic()
        fps = 0.0
        if len(self._read_times) >= 2:
            span = self._read_times[-1] - self._read_times[0]
            fps = round((len(self._read_times) - 1) / span, 2) if span > 0 else 0.0
        state = self._state
        if self._proc is not None and self._proc.poll() is not None:
            state = "reconnecting" if self.loop else "error"
        stall_after = max(3.0, 4.0 / max(1.0, float(self.fps)))
        if (state == "ok" and self._last_frame_at
                and now - self._last_frame_at > stall_after):
            state = "stalled"
        return {
            "camera_id": self.source_id,
            "state": state,
            "loop": bool(self.loop),
            "fps": fps if state == "ok" else 0.0,
            "measured_fps": fps,
            "dropped_frames": self._dropped,
            "frame_age_ms": (
                round((now - self._last_frame_at) * 1000.0, 1)
                if self._last_frame_at else None),
            "ffmpeg_log": self._ffmpeg_log.snapshot(),
        }

    def close(self) -> None:
        self._stop.set()
        self._close_proc()

    def _close_proc(self) -> None:
        if self._proc is not None:
            proc = self._proc
            try:
                proc.kill()
            except OSError:
                pass
            self._ffmpeg_log.close(proc)
            self._proc = None
        if self._reader is not None:
            self._reader.join(timeout=1.0)
            self._reader = None
