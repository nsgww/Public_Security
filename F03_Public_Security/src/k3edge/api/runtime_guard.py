"""Bounded HTTP concurrency and preview stream admission control."""
from __future__ import annotations

import os
import threading
import time
from http.server import ThreadingHTTPServer


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, value)


def _env_float(name: str, default: float, minimum: float = 1.0) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, value)


def process_resource_snapshot() -> dict:
    try:
        open_fds = len(os.listdir("/proc/self/fd"))
    except OSError:
        open_fds = None
    return {
        "threads": threading.active_count(),
        "open_fds": open_fds,
    }


class PreviewStreamLimiter:
    """Cap concurrent MJPEG responses and expire long-lived streams."""

    def __init__(self, *, max_per_camera: int = 4, max_total: int = 8,
                 max_duration_s: float = 0.0,
                 stall_timeout_s: float = 15.0):
        self.max_per_camera = max(1, int(max_per_camera))
        self.max_total = max(self.max_per_camera, int(max_total))
        self.max_duration_s = max(0.0, float(max_duration_s))
        self.stall_timeout_s = max(5.0, float(stall_timeout_s))
        self._lock = threading.Lock()
        self._active: dict[str, int] = {}
        self._total = 0
        self._started_at: list[float] = []

    def acquire(self, camera_id: str) -> bool:
        key = str(camera_id or "")
        with self._lock:
            current = self._active.get(key, 0)
            if self._total >= self.max_total:
                return False
            if current >= self.max_per_camera:
                return False
            self._active[key] = current + 1
            self._total += 1
            self._started_at.append(time.monotonic())
            return True

    def release(self, camera_id: str) -> None:
        key = str(camera_id or "")
        with self._lock:
            current = self._active.get(key, 0)
            if current <= 1:
                self._active.pop(key, None)
            else:
                self._active[key] = current - 1
            if self._total > 0:
                self._total -= 1
            if self._started_at:
                self._started_at.pop(0)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "active": self._total,
                "by_camera": dict(self._active),
                "max_per_camera": self.max_per_camera,
                "max_total": self.max_total,
                "max_duration_s": self.max_duration_s,
                "stall_timeout_s": self.stall_timeout_s,
            }


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Reject excess request threads instead of allowing unbounded growth."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, server_address, handler_class, *, max_workers: int = 32):
        super().__init__(server_address, handler_class)
        self._worker_slots = threading.BoundedSemaphore(
            max(1, int(max_workers)))

    def process_request(self, request, client_address) -> None:
        if not self._worker_slots.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Connection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._worker_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._worker_slots.release()

    def handle_error(self, request, client_address) -> None:
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError,
                            TimeoutError)):
            return
        super().handle_error(request, client_address)


def with_runtime_metrics(health_snapshot, limiter: PreviewStreamLimiter):
    """Decorate a health callback without changing existing fields."""
    if not callable(health_snapshot):
        return health_snapshot

    def wrapped():
        data = health_snapshot()
        if isinstance(data, dict):
            data["runtime_guard"] = {
                **process_resource_snapshot(),
                "preview_streams": limiter.snapshot(),
            }
        return data

    return wrapped


def configured_guards():
    limiter = PreviewStreamLimiter(
        max_per_camera=_env_int("K3_PREVIEW_MAX_CLIENTS_PER_CAMERA", 4),
        max_total=_env_int("K3_PREVIEW_MAX_CLIENTS", 8),
        stall_timeout_s=_env_float("K3_PREVIEW_STREAM_STALL_S", 15.0, 5.0),
    )
    max_workers = _env_int("K3_HTTP_MAX_WORKERS", 32)
    return limiter, max_workers
