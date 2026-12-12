"""RTSP 实时流源（ffmpeg 子进程解码，TCP 优先，退避重连）。

- rtsp_transport=tcp，H.264/H.265，凭据走 URI（日志不打印）
- 解码在子进程 + 读线程中完成，read() 永不阻塞主循环
- 断流按 1/2/4/8/16/30s 退避重连，健康状态实时上报
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time

import numpy as np

from ..config.credentials import resolve_runtime_uri
from ..domain import Frame
from .base import FrameSource
from .ffmpeg_log import FfmpegLogCapture
from .hw_decode import RawFrameOutput, decoder_input_args

_BACKOFF = (1, 2, 4, 8, 16, 30)


class RtspSource(FrameSource):
    can_retry = True

    def __init__(self, source_id: str, uri: str, width: int = 1920,
                 height: int = 1080, fps: float = 10,
                 connect_timeout_s: float = 8.0, read_timeout_s: float = 12.0):
        self.source_id = source_id
        self.uri = resolve_runtime_uri(source_id, uri)
        self.width, self.height = int(width), int(height)
        self.fps = float(fps)
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._lifecycle_lock = threading.Lock()
        # 推理慢于视频源时只保留最新画面，避免排队帧造成秒级延迟。
        self._q: queue.Queue = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._seq = 0
        self._t0 = 0.0
        self._state = "init"
        self._read_times: list[float] = []
        self._reconnects = 0
        self._attempt = 0
        self._next_retry = 0.0
        self.connect_timeout_s = float(connect_timeout_s)
        self.read_timeout_s = float(read_timeout_s)
        self._spawn_at = 0.0
        self._last_frame_at = 0.0
        self._dropped = 0
        self._frame_sink = None
        self._used_hw_decode = False
        self._hw_disabled = False
        self._frames_since_spawn = 0
        self._probe_started_at = 0.0
        self._probe_thread: threading.Thread | None = None
        self._stream_info = {
            "codec": "", "input_width": None, "input_height": None,
            "input_fps": None, "bitrate_kbps": None,
            "bitrate_measured_at": "",
        }
        self._ffmpeg_log = FfmpegLogCapture(f"rtsp:{source_id}")
        self._frame_output: RawFrameOutput | None = None

    def set_frame_sink(self, sink) -> None:
        """Receive decoded RGB bytes before they enter the analysis queue."""
        self._frame_sink = sink

    def open(self) -> None:
        self._stop.clear()
        self._state = "reconnecting"
        self._next_retry = 0.0

    def _spawn(self) -> None:
        with self._lifecycle_lock:
            if self._stop.is_set():
                return
            self._spawn_locked()

    def _spawn_locked(self) -> None:
        cmd = self.ffmpeg_command()
        self._frame_output = RawFrameOutput(self._used_hw_decode)
        cmd += self._frame_output.output_args()
        self._proc = subprocess.Popen(cmd, stdout=self._frame_output.popen_stdout(),
                                      stderr=subprocess.PIPE, bufsize=0)
        self._ffmpeg_log.attach(self._proc)
        self._q = queue.Queue(maxsize=1)
        self._reader = threading.Thread(
            target=self._reader_loop, args=(self._proc, self._q), daemon=True,
            name=f"rtsp-{self.source_id}")
        self._reader.start()
        self._t0 = time.time()
        self._seq = 0
        self._frames_since_spawn = 0
        self._spawn_at = time.monotonic()
        self._last_frame_at = 0.0
        if (self._probe_thread is None or not self._probe_thread.is_alive()) \
                and time.monotonic() - self._probe_started_at >= 60.0:
            self._probe_started_at = time.monotonic()
            self._probe_thread = threading.Thread(
                target=self._probe_stream, daemon=True,
                name=f"rtsp-probe-{self.source_id}")
            self._probe_thread.start()

    def _probe_stream(self) -> None:
        """Sample compressed input packets, not preview JPEG/raw output bytes."""
        try:
            info = subprocess.run([
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries",
                "stream=codec_name,width,height,avg_frame_rate,bit_rate",
                "-of", "json", self.uri,
            ], capture_output=True, timeout=8, check=False)
            payload = json.loads(info.stdout.decode("utf-8", "replace") or "{}")
            stream = (payload.get("streams") or [{}])[0]
            frame_rate = str(stream.get("avg_frame_rate", ""))
            measured_fps = None
            if "/" in frame_rate:
                num, den = frame_rate.split("/", 1)
                measured_fps = (
                    float(num) / float(den) if float(den) else None)
            started = time.monotonic()
            packets = subprocess.run([
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-read_intervals", "%+3", "-show_packets",
                "-show_entries", "packet=size", "-of", "csv=p=0", self.uri,
            ], capture_output=True, timeout=8, check=False)
            elapsed = max(0.1, time.monotonic() - started)
            total = 0
            for line in packets.stdout.decode("ascii", "ignore").splitlines():
                try:
                    total += int(line.split(",", 1)[0].strip())
                except ValueError:
                    continue
            bitrate = round(total * 8 / elapsed / 1000.0, 1) if total else None
            self._stream_info = {
                "codec": str(stream.get("codec_name", "")),
                "input_width": stream.get("width"),
                "input_height": stream.get("height"),
                "input_fps": (
                    round(measured_fps, 2)
                    if measured_fps is not None else None),
                "bitrate_kbps": bitrate,
                "bitrate_measured_at": time.strftime(
                    "%Y-%m-%dT%H:%M:%S%z"),
            }
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired,
                json.JSONDecodeError):
            return

    def ffmpeg_command(self) -> list[str]:
        """Low-latency RTSP command based on the vendor YOLOVision pipeline."""
        if self._hw_disabled:
            input_args = ["-threads", "1"]
            self._used_hw_decode = False
        else:
            input_args, self._used_hw_decode = decoder_input_args(self.uri)
        return [
            "ffmpeg", "-nostdin", "-v", "error", *input_args,
            "-filter_threads", "1",
            "-fflags", "nobuffer+discardcorrupt",
            "-flags", "low_delay",
            "-probesize", "32768", "-analyzeduration", "0",
            "-fpsprobesize", "0",
            "-max_delay", "0", "-reorder_queue_size", "0",
            "-rtsp_transport", "tcp", "-timeout", "5000000",
            "-i", self.uri, "-an",
            "-vf", (f"fps={self.fps:g},"
                    f"scale={self.width}:{self.height}:force_original_aspect_ratio=decrease,"
                    f"pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:color=black"),
            "-fps_mode", "passthrough",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
        ]

    def _reader_loop(self, proc: subprocess.Popen, q: queue.Queue) -> None:
        n = self.width * self.height * 3
        output = self._frame_output
        fallback = (proc.stdout.read if proc.stdout is not None
                    else lambda size: b"")
        while not self._stop.is_set():
            try:
                data = (output.read_exact(n, self._stop, fallback)
                        if output is not None else b"")
            except (OSError, ValueError):
                data = b""
            if len(data) != n:
                self._publish(q, None)
                return
            self._frames_since_spawn += 1
            if self._frame_sink is not None:
                try:
                    self._frame_sink(data, self.width, self.height)
                except Exception:
                    pass
            self._publish(q, data)

    def _publish(self, q: queue.Queue, data: bytes | None) -> None:
        """覆盖未消费帧，让 read() 始终拿到当前最新画面。"""
        while not self._stop.is_set():
            try:
                q.put_nowait(data)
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
            if time.monotonic() < self._next_retry:
                return None
            with self._lifecycle_lock:
                if self._stop.is_set():
                    return None
                try:
                    self._spawn_locked()
                except OSError:
                    self._schedule_retry()
                    return None
            if self._proc is None:
                return None
        try:
            data = self._q.get(timeout=0.25)
        except queue.Empty:
            if self._proc is not None and self._proc.poll() is not None:
                self._close_proc()
                self._schedule_retry()
                return None
            now = time.monotonic()
            if self._state == "ok":
                last = self._last_frame_at or self._spawn_at
                timeout = self.read_timeout_s
            else:
                last = self._spawn_at
                timeout = self.connect_timeout_s
            if now - last > timeout:
                self._close_proc()
                self._schedule_retry()
            return None
        if data is None:
            self._close_proc()
            self._schedule_retry()
            return None
        ts = time.time()
        arrival_mono = time.monotonic()
        seq = self._seq
        self._seq += 1
        self._attempt = 0
        self._state = "ok"
        self._last_frame_at = time.monotonic()
        now = time.monotonic()
        self._read_times = [t for t in self._read_times if now - t <= 5.0]
        self._read_times.append(now)
        return Frame(seq=seq, ts=ts, mono=arrival_mono,
                     image=np.frombuffer(data, dtype=np.uint8).reshape(
                         self.height, self.width, 3),
                     source_id=self.source_id, width=self.width,
                     height=self.height, media_ts=None,
                     arrival_wall_ts=ts, arrival_mono=arrival_mono,
                     stream_role="sub")

    def _schedule_retry(self) -> None:
        if self._used_hw_decode and self._frames_since_spawn == 0:
            self._hw_disabled = True
            print(
                f"[rtsp] {self.source_id} hardware decode unavailable, "
                "fallback to software")
        delay = _BACKOFF[min(self._attempt, len(_BACKOFF) - 1)]
        self._attempt += 1
        self._state = "reconnecting"
        self._reconnects += 1
        self._next_retry = time.monotonic() + delay
        print(f"[rtsp] {self.source_id} reconnecting in {delay}s")

    def _close_proc(self) -> None:
        with self._lifecycle_lock:
            proc = self._proc
            self._proc = None
            output = self._frame_output
            self._frame_output = None
            if proc is not None:
                try:
                    proc.kill()
                except OSError:
                    pass
                self._ffmpeg_log.close(proc)
                try:
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if output is not None:
                output.close()
            reader = self._reader
            self._reader = None
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1)

    def status(self) -> dict:
        fps = 0.0
        if len(self._read_times) >= 2:
            span = self._read_times[-1] - self._read_times[0]
            fps = round((len(self._read_times) - 1) / span, 2) if span > 0 else 0.0
        return {"camera_id": self.source_id, "state": self._state,
                "fps": fps if self._state == "ok" else 0.0, "measured_fps": fps,
                "reconnects": self._reconnects, "dropped_frames": self._dropped,
                "frame_age_ms": (
                    round((time.monotonic() - self._last_frame_at) * 1000, 1)
                    if self._last_frame_at else None),
                "ffmpeg_log": self._ffmpeg_log.snapshot(),
                **self._stream_info}

    def close(self) -> None:
        self._stop.set()
        self._close_proc()
