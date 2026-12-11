"""事件证据短片：环形帧缓存 + ffmpeg 异步截段。

契约与快照一致：落盘后返回 (path, sha256)，由调用方写入事件 detail。
边界：编码在独立线程串行执行，不阻塞实时链路；ffmpeg 缺失或编码失败时记录状态，
快照证据仍然有效；短片会明确标记 disabled/failed/missing，断流或存储不足时
只保留已有片段并标记截断，不补造证据。

窗口：默认触发前 pre_s 秒 + 触发后 post_s 秒（需求：前 10s / 后 20s）。
提交任务时若缓存尚未覆盖完整后窗，会在工作线程内等待后续帧推送，
最长等待 post_s + 宽限秒数；断流时按已有帧截段并在结果中标记截断。
"""
from __future__ import annotations

import hashlib
import os
import queue
import shutil
import subprocess
import threading
import time

import numpy as np


def _iso(ts: float) -> str:
    from ..domain import iso_from_ts
    return iso_from_ts(ts) if ts else ""


class ClipBuffer:
    """逐路环形帧缓存（按事件时间窗裁剪，内存有上限）。"""

    def __init__(self, window_s: float = 10.0, max_frames: int = 300):
        self.window_s = float(window_s)
        self.max_frames = int(max_frames)
        self._frames: dict[str, list[tuple[float, np.ndarray]]] = {}
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)

    def push(self, camera_id: str, ts: float, image) -> None:
        if image is None:
            return
        with self._cond:
            buf = self._frames.setdefault(camera_id, [])
            buf.append((ts, np.array(image, copy=True)))
            cutoff = ts - self.window_s
            while buf and (buf[0][0] < cutoff or len(buf) > self.max_frames):
                buf.pop(0)
            self._cond.notify_all()

    def snapshot(self, camera_id: str) -> list[tuple[float, np.ndarray]]:
        with self._lock:
            return list(self._frames.get(camera_id, []))

    def window(self, camera_id: str, start_ts: float, end_ts: float,
               wait_timeout: float = 0.0) -> list[tuple[float, np.ndarray]]:
        """取 [start_ts, end_ts] 内的帧；wait_timeout>0 时等到 end_ts 被覆盖或超时。"""
        deadline = time.monotonic() + max(0.0, wait_timeout)
        with self._cond:
            while True:
                buf = self._frames.get(camera_id, [])
                covered = bool(buf) and buf[-1][0] >= end_ts
                if covered or time.monotonic() >= deadline:
                    return [f for f in buf if start_ts <= f[0] <= end_ts]
                self._cond.wait(timeout=max(0.0, deadline - time.monotonic()))

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()


def _encode_ppm_clip(frames: list[tuple[float, np.ndarray]], fps: float,
                     out_path: str) -> tuple[bool, str]:
    """把内存帧序列编码为 H.264 MP4；成功返回 (True, sha256)。"""
    if not frames:
        return False, ""
    h, w = frames[0][1].shape[0], frames[0][1].shape[1]
    try:
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "image2pipe", "-framerate", str(fps), "-i", "-",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", out_path,
        ]
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError:
        return False, ""
    try:
        header = f"P6\n{w} {h}\n255\n".encode("ascii")
        for _, img in frames:
            if img.shape[0] != h or img.shape[1] != w:
                continue
            proc.stdin.write(header)
            proc.stdin.write(np.ascontiguousarray(img, dtype=np.uint8).tobytes())
        proc.stdin.close()
        code = proc.wait(timeout=60)
    except (BrokenPipeError, OSError, ValueError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            os.unlink(out_path)
        except OSError:
            pass
        return False, ""
    if code != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        try:
            os.unlink(out_path)
        except OSError:
            pass
        return False, ""
    digest = hashlib.sha256()
    with open(out_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return True, digest.hexdigest()


class ClipRecorder:
    """异步截段：事件触发时收集 [触发-pre_s, 触发+post_s] 窗口帧编码。"""

    def __init__(self, buffer: ClipBuffer, evidence_dir: str,
                 pre_s: float = 10.0, post_s: float = 20.0,
                 grace_s: float = 10.0, enabled: bool = True):
        self.buffer = buffer
        self.evidence_dir = evidence_dir
        self.pre_s = float(pre_s)
        self.post_s = float(post_s)
        self.grace_s = float(grace_s)
        ffmpeg_available = shutil.which("ffmpeg") is not None
        self.enabled = bool(enabled) and ffmpeg_available
        self.disabled_reason = (
            "disabled_by_config" if not enabled else
            "ffmpeg_unavailable" if not ffmpeg_available else "")
        self._queue: queue.Queue = queue.Queue(maxsize=32)
        self._thread: threading.Thread | None = None
        if self.enabled:
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name="clip-recorder")
            self._thread.start()

    def submit(self, camera_id: str, event_id: str, tag: str, fps: float,
               trigger_ts: float | None = None, done_cb=None,
               source_uri: str = "", variant: str = "privacy") -> bool:
        """入队一次截段；队列满时丢弃（快照证据不受影响）。

        done_cb(event_id, tag, path, digest, duration_s, truncated, start_iso,
        end_iso, source_uri, status, error, actual_start_iso, actual_end_iso)；
        失败时仍回调，由调用方在事件上记录失败/缺失状态。
        """
        start_iso = (
            _iso(trigger_ts - self.pre_s) if trigger_ts is not None else "")
        end_iso = (
            _iso(trigger_ts + self.post_s) if trigger_ts is not None else "")
        if not self.enabled:
            if done_cb is not None:
                self._done(done_cb, (
                    event_id, tag, "", "", 0.0, True,
                    start_iso, end_iso, source_uri,
                    "missing", self.disabled_reason, "", ""), variant)
            return False
        job = (camera_id, event_id, tag, float(fps), trigger_ts, done_cb,
               source_uri, variant)
        try:
            self._queue.put_nowait(job)
            return True
        except queue.Full:
            if done_cb is not None:
                self._done(done_cb, (
                    event_id, tag, "", "", 0.0, True,
                    start_iso, end_iso, source_uri,
                    "missing", "queue_full", "", ""), variant)
            return False

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            (camera_id, event_id, tag, fps, trigger_ts, done_cb, source_uri,
             variant) = job
            try:
                self._record_clip(
                    camera_id, event_id, tag, fps, trigger_ts, done_cb,
                    source_uri, variant)
            except Exception as exc:
                start_iso = (
                    _iso(trigger_ts - self.pre_s)
                    if trigger_ts is not None else "")
                end_iso = (
                    _iso(trigger_ts + self.post_s)
                    if trigger_ts is not None else "")
                if done_cb is not None:
                    try:
                        self._done(done_cb, (
                            event_id, tag, "", "", 0.0, True, start_iso,
                            end_iso, source_uri, "missing",
                            f"worker_error:{type(exc).__name__}", "", ""),
                                   variant)
                    except Exception:
                        pass

    def _record_clip(self, camera_id: str, event_id: str, tag: str,
                     fps: float, trigger_ts: float | None, done_cb,
                     source_uri: str, variant: str = "privacy") -> None:
        start_iso = end_iso = ""
        if trigger_ts is None:
            frames = self.buffer.snapshot(camera_id)
            truncated = False
            start_iso = _iso(frames[0][0]) if frames else ""
            end_iso = _iso(frames[-1][0]) if frames else ""
        else:
            start_ts = trigger_ts - self.pre_s
            end_ts = trigger_ts + self.post_s
            start_iso = _iso(start_ts)
            end_iso = _iso(end_ts)
            frames = self.buffer.window(
                camera_id, start_ts, end_ts,
                wait_timeout=self.post_s + self.grace_s)
            frame_tolerance = max(0.05, 1.0 / max(fps, 1.0))
            pre_complete = bool(
                frames and frames[0][0] <= start_ts + frame_tolerance)
            post_complete = bool(
                frames and frames[-1][0] >= end_ts - frame_tolerance)
            truncated = not (pre_complete and post_complete)
        actual_start_iso = _iso(frames[0][0]) if frames else ""
        actual_end_iso = _iso(frames[-1][0]) if frames else ""
        if len(frames) < 2:
            if done_cb is not None:
                self._done(done_cb, (
                    event_id, tag, "", "", 0.0, True, start_iso,
                    end_iso, source_uri, "missing", "insufficient_frames",
                    actual_start_iso, actual_end_iso), variant)
            return
        out_path = os.path.join(
            self.evidence_dir, f"{event_id}.{tag}.{variant}.mp4")
        ok, digest = _encode_ppm_clip(frames, fps, out_path)
        if not ok:
            if done_cb is not None:
                self._done(done_cb, (
                    event_id, tag, "", "", 0.0, True, start_iso,
                    end_iso, source_uri, "missing", "encode_failed",
                    actual_start_iso, actual_end_iso), variant)
            return
        if done_cb is not None:
            duration = max(0.0, frames[-1][0] - frames[0][0])
            self._done(done_cb, (
                event_id, tag, out_path, digest, round(duration, 2),
                truncated, start_iso, end_iso, source_uri,
                "truncated" if truncated else "ready", "",
                actual_start_iso, actual_end_iso), variant)

    @staticmethod
    def _done(done_cb, args: tuple, variant: str) -> None:
        """扩展 variant，同时兼容旧 callback 签名。"""
        try:
            done_cb(*args, variant=variant)
        except TypeError as exc:
            if "variant" not in str(exc):
                raise
            done_cb(*args)

    def close(self) -> None:
        if not self.enabled:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None:
            self._thread.join(timeout=120)
