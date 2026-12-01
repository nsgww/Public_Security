"""录像文件回放源（ffmpeg 子进程解码，RGB24 管道）。

边界：与 FrameSource 接口一致；用于"回放验证"流程（需求 3.3）。
时间戳按文件帧率重建（不跟墙钟），事件与片段可重复复现。
"""
from __future__ import annotations

import subprocess
import time

import numpy as np

from ..domain import Frame
from .base import FrameSource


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
        self._seq = 0
        self._t0 = 0.0
        self._state = "init"
        self._read_times: list[float] = []

    def open(self) -> None:
        pw, ph, pfps = _probe(self.uri)
        self.width = self.req_width or pw
        self.height = self.req_height or ph
        if not self.fps:
            self.fps = pfps or 10.0
        self._spawn()
        self._state = "ok"
        print(f"[file] {self.source_id} {self.uri} "
              f"{self.width}x{self.height} @ {self.fps:g}fps")

    def _spawn(self) -> None:
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-re", "-i", self.uri]
        vf = [f"fps={self.fps:g}"]
        if self.width and self.height:
            vf.append(f"scale={self.width}:{self.height}")
        cmd += ["-vf", ",".join(vf), "-an", "-f", "rawvideo",
                "-pix_fmt", "rgb24", "-"]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL)
        self._t0 = time.time()
        self._seq = 0

    def read(self) -> Frame | None:
        if self._proc is None or self._proc.stdout is None:
            return None
        n = self.width * self.height * 3
        data = self._proc.stdout.read(n)
        if len(data) < n:
            if self.loop:
                self.close()
                self._spawn()
                return self.read()
            self._state = "exhausted"
            return None
        ts = self._t0 + self._seq / self.fps
        frame = Frame(seq=self._seq, ts=ts, mono=ts - self._t0,
                      image=np.frombuffer(data, dtype=np.uint8).reshape(
                          self.height, self.width, 3),
                      source_id=self.source_id, width=self.width,
                      height=self.height)
        self._seq += 1
        now = time.monotonic()
        self._read_times = [t for t in self._read_times if now - t <= 5.0]
        self._read_times.append(now)
        return frame

    def status(self) -> dict:
        fps = 0.0
        if len(self._read_times) >= 2:
            span = self._read_times[-1] - self._read_times[0]
            fps = round((len(self._read_times) - 1) / span, 2) if span > 0 else 0.0
        return {"camera_id": self.source_id, "state": self._state,
                "fps": fps or float(self.fps), "measured_fps": fps}

    def close(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
            except OSError:
                pass
            self._proc = None
