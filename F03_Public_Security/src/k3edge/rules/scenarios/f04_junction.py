"""F04 农村路口临时信号控制（进口需求侧）。

逻辑：进口检测区内车辆存在（持续 confirm_s 确认）→ demand_on；
持续 clear_s 无车 → demand_off。统计最久等待时长随 quality 上报。
边界：只提交"需求"；相位仲裁/互锁在信号机侧；视频异常时由 app 抑制（quality 标记）。
"""
from __future__ import annotations

from ...config.models import ScenarioCfg
from ...domain import ObjClass, Severity, Track
from ..engine import RuleHit
from ..geometry import point_in_polygon


class F04JunctionRule:
    def __init__(self, cfg: ScenarioCfg):
        self.cfg = cfg
        p = cfg.params
        self.zones = [
            zone for zone in cfg.zones
            if zone.kind in ("polygon", "rect")
            and not zone.attrs.get("exclude", False)]
        self.junction_id = str(p.get("junction_id", "jct-demo"))
        self.approach_id = str(p.get("approach_id", "east"))
        self.ttl_ms = int(p.get("ttl_ms", 8000))
        self.confirm_s = float(p.get("confirm_s", 2))
        self.clear_s = float(p.get("clear_s", 3))
        self._present_since: float | None = None
        self._clear_since: float | None = None
        self._demand_active = False
        self._first_wait_ts: float | None = None

    def update(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        n = 0
        oldest_first_seen: float | None = None
        for t in tracks:
            if t.cls is not ObjClass.VEHICLE:
                continue
            if any(point_in_polygon(t.det.foot, zone.points)
                   for zone in self.zones):
                n += 1
                if oldest_first_seen is None or t.first_seen < oldest_first_seen:
                    oldest_first_seen = t.first_seen

        if n > 0:
            self._clear_since = None
            if self._first_wait_ts is None:
                self._first_wait_ts = oldest_first_seen if oldest_first_seen is not None else ts
            if not self._demand_active:
                if self._present_since is None:
                    self._present_since = ts
                if ts - self._present_since >= self.confirm_s:
                    self._demand_active = True
                    return [RuleHit("demand_on", ts, Severity.INFO, {
                        "junction_id": self.junction_id, "approach_id": self.approach_id,
                        "req_type": "vehicle_present", "ttl_ms": self.ttl_ms,
                        "quality": {"vehicles": n,
                                    "max_wait_s": round(ts - self._first_wait_ts, 2)},
                    })]
        else:
            self._present_since = None
            if self._demand_active:
                if self._clear_since is None:
                    self._clear_since = ts
                if ts - self._clear_since >= self.clear_s:
                    self._demand_active = False
                    self._first_wait_ts = None
                    return [RuleHit("demand_off", ts, Severity.INFO, {
                        "junction_id": self.junction_id, "approach_id": self.approach_id,
                    })]
        return []
