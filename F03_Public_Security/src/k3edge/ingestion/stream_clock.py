"""主、子码流时钟对齐（不修改系统墙钟）。"""
from __future__ import annotations

from collections import deque
from statistics import median
import threading


class StreamClockAligner:
    """用滑窗估计两个流在同一 monotonic 时基上的媒体时间偏移。"""

    def __init__(self, limit_ms: float = 500.0, window_size: int = 31,
                 min_samples: int = 3, enter_count: int = 3,
                 exit_count: int = 3):
        self.limit_ms = float(limit_ms)
        self.min_samples = max(1, int(min_samples))
        self.enter_count = max(1, int(enter_count))
        self.exit_count = max(1, int(exit_count))
        self._samples = deque(maxlen=max(3, int(window_size)))
        self._latest: dict[str, tuple[float | None, float]] = {}
        self._bad = self._good = 0
        self._within = True
        self._degraded = False
        self._lock = threading.Lock()

    def update(self, stream_role: str, media_ts: float | None,
               arrival_mono: float) -> dict:
        role = str(stream_role).lower()
        if role not in ("main", "sub"):
            raise ValueError("stream_role must be 'main' or 'sub'")
        media = None if media_ts is None else float(media_ts)
        arrival = float(arrival_mono)
        with self._lock:
            self._latest[role] = (media, arrival)
            if len(self._latest) == 2:
                main, sub = self._latest["main"], self._latest["sub"]
                if main[0] is not None and sub[0] is not None:
                    # media-arrival 是该流媒体时钟到 monotonic 的映射常数。
                    value = ((sub[0] - sub[1]) - (main[0] - main[1])) * 1000.0
                    self._degraded = False
                else:
                    # 无媒体时间时只能比较到达时刻；结果不能称为已校准。
                    value = (sub[1] - main[1]) * 1000.0
                    self._degraded = True
                self._samples.append(value)
                self._debounce(abs(value) <= self.limit_ms)
            return self._snapshot_unlocked()

    observe = update

    def _debounce(self, good: bool) -> None:
        if good:
            self._good += 1
            self._bad = 0
            if not self._within and self._good >= self.exit_count:
                self._within = True
        else:
            self._bad += 1
            self._good = 0
            if self._within and self._bad >= self.enter_count:
                self._within = False

    def _snapshot_unlocked(self) -> dict:
        offset = median(self._samples) if self._samples else None
        jitter = (median(abs(x - offset) for x in self._samples)
                  if offset is not None else None)
        calibrated = len(self._samples) >= self.min_samples
        return {
            "offset_ms": None if offset is None else round(offset, 3),
            "jitter_ms": None if jitter is None else round(jitter, 3),
            "calibrated": calibrated,
            "within_limit": self._within,
            "degraded": self._degraded,
            "degraded_reason": "arrival_time_only" if self._degraded else "",
            "basis": "arrival_monotonic" if self._degraded else "media_timestamp",
            "limit_ms": self.limit_ms,
            "samples": len(self._samples),
        }

    def snapshot(self) -> dict:
        with self._lock:
            return self._snapshot_unlocked()
