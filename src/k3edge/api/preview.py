"""Low-latency latest-frame preview encoding and MJPEG handoff."""
from __future__ import annotations

import collections
import io
import struct
import threading
import time

import numpy as np


def encode_bmp(image) -> bytes:
    """Encode an HxWx3 RGB uint8 frame as a browser-compatible 24-bit BMP."""
    rgb = np.asarray(image, dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("preview frame must be HxWx3")
    h, w = rgb.shape[:2]
    row_size = (w * 3 + 3) & ~3
    pixels = np.zeros((h, row_size), dtype=np.uint8)
    pixels[:, :w * 3] = rgb[::-1, :, ::-1].reshape(h, w * 3)
    image_size = row_size * h
    file_size = 54 + image_size
    file_header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54)
    dib_header = struct.pack(
        "<IiiHHIIiiII", 40, w, h, 1, 24, 0, image_size, 2835, 2835, 0, 0)
    return file_header + dib_header + pixels.tobytes()


def _preview_size(width: int, height: int, max_width: int,
                  max_height: int) -> tuple[int, int]:
    scales = [1.0]
    if max_width > 0:
        scales.append(float(max_width) / max(1, width))
    if max_height > 0:
        scales.append(float(max_height) / max(1, height))
    scale = min(scales)
    return (max(1, int(round(width * scale))),
            max(1, int(round(height * scale))))


def encode_preview(image, *, quality: int = 72, max_width: int = 0,
                   max_height: int = 0) -> tuple[str, bytes]:
    """Encode JPEG with OpenCV first, then Pillow, finally BMP."""
    rgb = np.asarray(image, dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("preview frame must be HxWx3")
    height, width = rgb.shape[:2]
    out_width, out_height = _preview_size(
        width, height, int(max_width), int(max_height))
    quality = max(30, min(95, int(quality)))

    # OpenCV is materially faster than Pillow on the K3 CPU.  The source
    # frame is RGB, while imencode expects BGR.
    try:
        import cv2
        if (out_width, out_height) != (width, height):
            rgb = cv2.resize(
                rgb, (out_width, out_height), interpolation=cv2.INTER_AREA)
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        ok, output = cv2.imencode(
            ".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok:
            return "image/jpeg", output.tobytes()
    except Exception:
        pass

    try:
        from PIL import Image
    except ImportError:
        return "image/bmp", encode_bmp(image)
    pil_image = Image.fromarray(rgb, mode="RGB")
    if (out_width, out_height) != (width, height):
        pil_image = pil_image.resize(
            (out_width, out_height), resample=Image.Resampling.BILINEAR)
    output = io.BytesIO()
    pil_image.save(
        output, format="JPEG", quality=quality, optimize=False,
        progressive=False)
    return "image/jpeg", output.getvalue()


class PreviewStore:
    def __init__(self, max_age_s: float = 10.0, max_fps: float = 8.0,
                 max_width: int = 0, max_height: int = 0,
                 jpeg_quality: int = 72):
        self.max_age_s = float(max_age_s)
        self.max_fps = max(1.0, float(max_fps))
        self.max_width = max(0, int(max_width))
        self.max_height = max(0, int(max_height))
        self.jpeg_quality = max(30, min(95, int(jpeg_quality)))
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._items: dict[str, tuple[float, str, bytes, int, float]] = {}
        self._pending: dict[str, tuple[float, bytes | np.ndarray, int, int]] = {}
        self._next_due: dict[str, float] = {}
        self._stats: dict[str, dict] = {}
        self._thread = threading.Thread(
            target=self._encode_loop, daemon=True, name="preview-encoder")
        self._thread.start()

    def _camera_stats(self, camera_id: str) -> dict:
        return self._stats.setdefault(camera_id, {
            "frames_in": 0,
            "frames_out": 0,
            "frames_dropped": 0,
            "published_at": collections.deque(maxlen=32),
            "source_ts": 0.0,
            "publish_ts": 0.0,
            "last_bytes": 0,
            "last_age_ms": 0.0,
            "last_encode_ms": 0.0,
            "last_content_type": "",
        })

    def submit_raw(self, camera_id: str, data: bytes, width: int,
                   height: int) -> None:
        now = time.monotonic()
        with self._cond:
            stats = self._camera_stats(camera_id)
            stats["frames_in"] += 1
            if camera_id in self._pending:
                stats["frames_dropped"] += 1
            self._pending[camera_id] = (now, data, int(width), int(height))
            self._cond.notify_all()

    def submit_image(self, camera_id: str, image) -> None:
        rgb = np.asarray(image, dtype=np.uint8)
        now = time.monotonic()
        with self._cond:
            stats = self._camera_stats(camera_id)
            stats["frames_in"] += 1
            if camera_id in self._pending:
                stats["frames_dropped"] += 1
            self._pending[camera_id] = (now, rgb, rgb.shape[1], rgb.shape[0])
            self._cond.notify_all()

    def update(self, camera_id: str, image) -> None:
        """Synchronous compatibility path used by tests and snapshots."""
        started = time.perf_counter()
        content_type, payload = encode_preview(
            image, quality=self.jpeg_quality, max_width=self.max_width,
            max_height=self.max_height)
        encode_ms = (time.perf_counter() - started) * 1000.0
        now = time.monotonic()
        with self._cond:
            self._publish_locked(
                camera_id, content_type, payload, now, encode_ms=encode_ms)
            self._cond.notify_all()

    def _encode_loop(self) -> None:
        while not self._stop.is_set():
            with self._cond:
                while not self._pending and not self._stop.is_set():
                    self._cond.wait(timeout=0.5)
                if self._stop.is_set():
                    return
                now = time.monotonic()
                ready = [cid for cid in self._pending
                         if now >= self._next_due.get(cid, 0.0)]
                if not ready:
                    wait_s = min(
                        self._next_due[cid] - now for cid in self._pending
                        if cid in self._next_due)
                    self._cond.wait(timeout=max(0.001, wait_s))
                    continue
                camera_id = ready[0]
                source_ts, payload, width, height = self._pending.pop(camera_id)
            try:
                if isinstance(payload, np.ndarray):
                    image = payload
                else:
                    image = np.frombuffer(payload, dtype=np.uint8).reshape(
                        height, width, 3)
                started = time.perf_counter()
                content_type, jpeg = encode_preview(
                    image, quality=self.jpeg_quality,
                    max_width=self.max_width, max_height=self.max_height)
                encode_ms = (time.perf_counter() - started) * 1000.0
            except Exception:
                with self._cond:
                    self._next_due[camera_id] = time.monotonic() + 0.2
                    self._cond.notify_all()
                continue
            now = time.monotonic()
            with self._cond:
                self._publish_locked(
                    camera_id, content_type, jpeg, source_ts, now,
                    encode_ms=encode_ms)
                self._next_due[camera_id] = now + 1.0 / self.max_fps
                self._cond.notify_all()

    def _publish_locked(self, camera_id: str, content_type: str, payload: bytes,
                        source_ts: float, now: float | None = None,
                        encode_ms: float = 0.0) -> None:
        now = now or time.monotonic()
        stats = self._camera_stats(camera_id)
        seq = self._items.get(camera_id, (0, "", b"", 0, 0))[3] + 1
        age_ms = max(0.0, (now - source_ts) * 1000.0)
        self._items[camera_id] = (
            now, content_type, payload, seq, source_ts)
        stats["frames_out"] += 1
        stats["published_at"].append(now)
        stats["source_ts"] = source_ts
        stats["publish_ts"] = now
        stats["last_bytes"] = len(payload)
        stats["last_age_ms"] = round(age_ms, 1)
        stats["last_encode_ms"] = round(max(0.0, encode_ms), 1)
        stats["last_content_type"] = content_type

    def get(self, camera_id: str) -> tuple[str, bytes] | None:
        with self._cond:
            item = self._items.get(camera_id)
            if item is None:
                return None
            created, content_type, payload, _, _ = item
            if time.monotonic() - created > self.max_age_s:
                return None
            return content_type, payload

    def clear(self, camera_id: str) -> None:
        with self._cond:
            self._items.pop(camera_id, None)
            self._pending.pop(camera_id, None)
            self._next_due.pop(camera_id, None)
            self._stats.pop(camera_id, None)
            self._cond.notify_all()

    def wait_next(self, camera_id: str, last_seq: int,
                  timeout: float = 5.0) -> dict | None:
        deadline = time.monotonic() + max(0.1, float(timeout))
        with self._cond:
            while not self._stop.is_set():
                item = self._items.get(camera_id)
                if item is not None and item[3] > last_seq:
                    created, content_type, payload, seq, source_ts = item
                    if time.monotonic() - created <= self.max_age_s:
                        return {
                            "seq": seq,
                            "content_type": content_type,
                            "payload": payload,
                            "age_ms": round(
                                max(0.0, (created - source_ts) * 1000.0), 1),
                        }
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return None
                self._cond.wait(timeout=remain)
        return None

    def stats(self, camera_id: str) -> dict:
        with self._cond:
            stats = self._camera_stats(camera_id)
            now = time.monotonic()
            recent = [t for t in stats["published_at"] if now - t <= 5.0]
            fps = 0.0
            if len(recent) >= 2:
                span = recent[-1] - recent[0]
                fps = (len(recent) - 1) / span if span > 0 else 0.0
            item = self._items.get(camera_id)
            age_ms = 0.0
            if item is not None:
                age_ms = max(0.0, (now - item[0]) * 1000.0)
            return {
                "preview_fps": round(fps, 1),
                "preview_age_ms": round(age_ms, 1),
                "preview_encode_ms": stats["last_encode_ms"],
                "preview_source_age_ms": stats["last_age_ms"],
                "preview_jpeg_bytes": stats["last_bytes"],
                "preview_frames_in": stats["frames_in"],
                "preview_frames_out": stats["frames_out"],
                "preview_dropped": stats["frames_dropped"],
            }

    def close(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        self._thread.join(timeout=3.0)
