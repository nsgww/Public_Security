"""事件证据短片：环形帧缓存 + ffmpeg 异步截段。

契约与快照一致：落盘后返回 (path, sha256)，由调用方写入事件 detail。
边界：编码在独立线程串行执行，不阻塞实时链路；ffmpeg 缺失或编码失败时静默降级，
快照证据仍然有效（断流或存储不足时标记缺失，不补造证据）。
"""
from __future__ import annotations

import hashlib
import os
import queue
import shutil
import subprocess
import threading

import numpy as np


class ClipBuffer:
    """逐路环形帧缓存（按事件时间窗裁剪，内存有上限）。"""

    def __init__(self, window_s: float = 6.0, max_frames: int = 120):
        self.window_s = float(window_s)
        self.max_frames = int(max_frames)
        self._frames: dict[str, list[tuple[float, np.ndarray]]] = {}
        self._lock = threading.Lock()

    def push(self, camera_id: str, ts: float, image) -> None:
        if image is None:
            return
        with self._lock:
            buf = self._frames.setdefault(camera_id, [])
            buf.append((ts, np.array(image, copy=True)))
            cutoff = ts - self.window_s
            while buf and (buf[0][0] < cutoff or len(buf) > self.max_frames):
                buf.pop(0)

    def snapshot(self, camera_id: str) -> list[tuple[float, np.ndarray]]:
        with self._lock:
            return list(self._frames.get(camera_id, []))

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()


def _encode_ppm_clip(frames: list[tuple[float, np.ndarray]], fps: float,
                     out_path: str) -> tuple[bool, str]:
    """把内存帧序列编码为 H.264 MP4；成功返回 (True, sha256)。"""
    if not frames:
        return False, ""
    h, w = frames[0][1].shape[0], frames[0][1].shape[1]
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "image2pipe", "-framerate", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", out_path,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        header = f"P6\n{w} {h}\n255\n".encode("ascii")
        for _, img in frames:
            if img.shape[0] != h or img.shape[1] != w:
                continue
            proc.stdin.write(header)
            proc.stdin.write(np.ascontiguousarray(img, dtype=np.uint8).tobytes())
        proc.stdin.close()
        code = proc.wait(timeout=60)
    except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
        proc.kill()
        return False, ""
    if code != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        return False, ""
    digest = hashlib.sha256()
    with open(out_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return True, digest.hexdigest()


class ClipRecorder:
    """异步截段：事件触发时取缓存帧编码，完成回调写回事件。"""

    def __init__(self, buffer: ClipBuffer, evidence_dir: str):
        self.buffer = buffer
        self.evidence_dir = evidence_dir
        self.enabled = shutil.which("ffmpeg") is not None
        self._queue: queue.Queue = queue.Queue(maxsize=32)
        self._thread: threading.Thread | None = None
        if self.enabled:
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name="clip-recorder")
            self._thread.start()

    def submit(self, camera_id: str, event_id: str, tag: str, fps: float,
               done_cb=None) -> bool:
        """入队一次截段；队列满时丢弃（快照证据不受影响）。"""
        if not self.enabled:
            return False
        job = (camera_id, event_id, tag, float(fps), done_cb)
        try:
            self._queue.put_nowait(job)
            return True
        except queue.Full:
            return False

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            camera_id, event_id, tag, fps, done_cb = job
            frames = self.buffer.snapshot(camera_id)
            if len(frames) < 2:
                continue
            out_path = os.path.join(self.evidence_dir, f"{event_id}.{tag}.mp4")
            ok, digest = _encode_ppm_clip(frames, fps, out_path)
            if ok and done_cb is not None:
                duration = max(0.0, frames[-1][0] - frames[0][0])
                done_cb(event_id, tag, out_path, digest, round(duration, 2))

    def close(self) -> None:
        if not self.enabled:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None:
            self._thread.join(timeout=120)
