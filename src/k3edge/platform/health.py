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

    def disk_info(self) -> dict:
        path = os.path.abspath(self.data_dir)
        try:
            usage = shutil.disk_usage(path)
            used_percent = round(usage.used / usage.total * 100.0, 1)
        except OSError:
            return {
                "used_percent": -1.0, "free_bytes": None,
                "total_bytes": None, "path": path,
            }
        return {
            "used_percent": used_percent,
            "free_bytes": int(usage.free),
            "total_bytes": int(usage.total),
            "path": path,
        }

    def disk_used_pct(self) -> float:
        return float(self.disk_info()["used_percent"])

    def snapshot(self, signal_info: dict, counts: dict) -> dict:
        disk = self.disk_info()
        pct = float(disk["used_percent"])
        sources = list(self._sources.values())
        online = sum(source.get("state") == "ok" for source in sources)
        reconnecting = sum(
            source.get("state") == "reconnecting" for source in sources)
        return {
            "device": {
                "uptime_s": round(time.monotonic() - self._start, 1),
                "disk_used_pct": pct,
                "disk_low_watermark": pct >= self.low_watermark_pct,
            },
            "cameras": {
                "total": len(sources),
                "online": online,
                "offline": len(sources) - online - reconnecting,
                "reconnecting": reconnecting,
            },
            "disk": disk,
            "sources": sources,
            "time": {"source": "local", "offset_ms": 0},
            "signal": signal_info,
            "counts": counts,
        }
