"""健康监控：设备 / 视频源 / 磁盘 / 信控 / 业务计数。

边界：只采集与聚合状态，不做处置；低水位判定供 API 与看门狗使用。
"""
from __future__ import annotations

import os
import glob
import shutil
import time


class HealthMonitor:
    def __init__(self, data_dir: str, low_watermark_pct: float = 90.0,
                 time_authority=None):
        self.data_dir = data_dir
        self.low_watermark_pct = low_watermark_pct
        self.time_authority = time_authority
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
                "used_percent": -1.0,
                "free_bytes": None,
                "total_bytes": None,
                "path": path,
            }
        return {
            "used_percent": used_percent,
            "free_bytes": int(usage.free),
            "total_bytes": int(usage.total),
            "path": path,
        }

    def disk_used_pct(self) -> float:
        return float(self.disk_info()["used_percent"])

    @staticmethod
    def _process_info() -> dict:
        rss_mib = None
        try:
            with open("/proc/self/status", encoding="ascii") as stream:
                for line in stream:
                    if line.startswith("VmRSS:"):
                        rss_mib = round(int(line.split()[1]) / 1024.0, 1)
                        break
        except (OSError, ValueError, IndexError):
            pass
        return {
            "pid": os.getpid(),
            "status": "running",
            "rss_mib": rss_mib,
            "metrics_source": "procfs" if rss_mib is not None else "unavailable",
        }

    @staticmethod
    def _temperature_info() -> dict:
        zones = []
        for path in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
            try:
                with open(path, encoding="ascii") as stream:
                    raw = float(stream.read().strip())
                zone_dir = os.path.dirname(path)
                try:
                    with open(os.path.join(zone_dir, "type"),
                              encoding="ascii") as stream:
                        zone_type = stream.read().strip()
                except OSError:
                    zone_type = os.path.basename(zone_dir)
                celsius = raw / 1000.0 if abs(raw) > 1000 else raw
                zones.append({
                    "type": zone_type,
                    "temperature_c": round(celsius, 1),
                })
            except (OSError, ValueError):
                continue
        return {
            "status": "available" if zones else "unavailable",
            "board_celsius": max(
                (zone["temperature_c"] for zone in zones), default=None),
            "zones": zones,
        }

    def _time_info(self) -> dict:
        if self.time_authority is not None:
            return self.time_authority.snapshot()
        return {
            "source": "unavailable", "time_source": "unavailable",
            "sync_status": "unavailable", "status": "unavailable",
            "synchronized": False, "offset_ms": None,
            "clock_jump": False, "control_allowed": False,
            "alert": True, "alert_reason": "time_sync_unavailable",
        }

    def snapshot(self, signal_info: dict, counts: dict,
                 notification_info: dict | None = None) -> dict:
        disk = self.disk_info()
        pct = float(disk["used_percent"])
        notifications = dict(notification_info or {})
        notifications.setdefault(
            "pending_count", int(counts.get("outbox_pending", 0)))
        link_status = signal_info.get("link_status", "unknown")
        sources = list(self._sources.values())
        online = sum(source.get("state") == "ok" for source in sources)
        reconnecting = sum(
            source.get("state") == "reconnecting" for source in sources)
        return {
            "device": {
                "uptime_s": round(time.monotonic() - self._start, 1),
                "disk_used_pct": pct,
                "disk_low_watermark": pct >= self.low_watermark_pct,
                "temperature": self._temperature_info(),
            },
            "cameras": {
                "total": len(sources),
                "online": online,
                "offline": len(sources) - online - reconnecting,
                "reconnecting": reconnecting,
            },
            "disk": disk,
            "process": self._process_info(),
            "sources": sources,
            "time": self._time_info(),
            "signal": signal_info,
            "control_link": {
                "status": link_status,
                "fault": signal_info.get("fault"),
                "source_ts": signal_info.get("source_ts"),
            },
            "notifications": notifications,
            "counts": counts,
        }
