"""F01 公共区域人员聚集预警。

逻辑：监测区内脚点计数（排除区过滤）→ 分级持续门限 → 一轮聚集一个关联键(zone_id)。
边界：只产出 RuleHit；去重/事件 ID 关联由 app 按 payload.key 完成。
"""
from __future__ import annotations

from ...config.models import ScenarioCfg
from ...domain import ObjClass, Track
from ..engine import CountDurationRule, RuleHit
from ..geometry import point_in_polygon


class F01GatheringRule:
    def __init__(self, cfg: ScenarioCfg):
        self.cfg = cfg
        p = cfg.params
        self.watch = [z for z in cfg.zones
                      if z.kind in ("polygon", "rect")
                      and z.attrs.get("category", "watch") == "watch"
                      and not z.attrs.get("exclude", False)]
        self.excludes = [z for z in cfg.zones
                         if z.kind in ("polygon", "rect")
                         and z.attrs.get("exclude", False)]
        self.core = CountDurationRule(
            warn_n=int(p.get("warn_n", 20)), warn_s=float(p.get("warn_s", 10)),
            esc_n=int(p.get("esc_n", 30)), esc_s=float(p.get("esc_s", 15)),
            rec_n=int(p.get("rec_n", 15)), rec_s=float(p.get("rec_s", 20)),
            cooldown_s=float(p.get("cooldown_s", 0)),
        )
        self.peak = 0

    def _count(self, tracks: list[Track]) -> int:
        n = 0
        for t in tracks:
            if t.cls is not ObjClass.PERSON:
                continue
            foot = t.det.foot
            if any(point_in_polygon(foot, z.points) for z in self.excludes):
                continue
            if any(point_in_polygon(foot, z.points) for z in self.watch):
                n += 1
        return n

    def update(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        count = self._count(tracks)
        self.peak = max(self.peak, count) if self.core.phase.name != "IDLE" else count
        hit = self.core.update(ts, count)
        if hit is None:
            return []
        zone_id = ",".join(zone.zone_id for zone in self.watch)
        hit.payload.update({
            "key": f"F01:{zone_id}", "zone_id": zone_id,
            "count": count, "peak": max(self.peak, count),
        })
        if hit.kind == "event_recover":
            hit.payload["peak"] = self.peak
            self.peak = 0
        return [hit]
