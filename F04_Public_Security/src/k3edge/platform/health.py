"""健康监控：设备 / 视频源 / 磁盘 / 信控 / 业务计数。

边界：只采集与聚合状态，不做处置；低水位判定供 API 与看门狗使用。
"""
from __future__ import annotations

import os
import shutil
import time


class HealthMonitor:
    def __init__(self, data_dir: str, low_watermark_pct: float = 90.0):
        self.data_dir = data_dir
        self.low_watermark_pct = low_watermark_pct
        self._start = time.monotonic()
        self._sources: dict[str, dict] = {}

    def update_source(self, status: dict) -> None:
        cid = status.get("camera_id")
        if cid:
            self._sources[cid] = dict(status)

    def disk_used_pct(self) -> float:
        try:
            usage = shutil.disk_usage(os.path.abspath(self.data_dir))
            return round(usage.used / usage.total * 100.0, 1)
        except OSError:
            return -1.0

    def snapshot(self, signal_info: dict, counts: dict) -> dict:
        pct = self.disk_used_pct()
        return {
            "device": {
                "uptime_s": round(time.monotonic() - self._start, 1),
                "disk_used_pct": pct,
                "disk_low_watermark": pct >= self.low_watermark_pct,
            },
            "sources": list(self._sources.values()),
            "time": {"source": "local", "offset_ms": 0},
            "signal": signal_info,
            "counts": counts,
        }
