"""F03 校门护学与车辆让行检测（Demo 版）。

实现：
- 候行计时 → 过街需求(demand_on/demand_off)；
- 斑马线占用上报（供信号机保留保护时间）；
- 疑似未让行：行人占用斑马线时，车辆以有效速度越过停止线 → 疑似事件（交人工复核）。
边界：只输出疑似事件，不做自动处罚；车辆停止线礼让不产生事件。
"""
from __future__ import annotations

from ...config.models import ScenarioCfg
from ...domain import ObjClass, Severity, Track
from ..engine import RuleHit
from ..geometry import point_in_polygon, segments_intersect


class F03SchoolRule:
    def __init__(self, cfg: ScenarioCfg):
        self.cfg = cfg
        p = cfg.params
        self.waiting = cfg.zone_by_category("waiting")
        self.zebra = cfg.zone_by_category("zebra")
        self.lane = cfg.zone_by_category("vehicle_lane")
        self.stop_line = cfg.zone_by_category("stop_line")
        self.junction_id = str(p.get("junction_id", "jct-school"))
        self.approach_id = str(p.get("approach_id", "ped"))
        self.ttl_ms = int(p.get("ttl_ms", 15000))
        self.req_n = int(p.get("req_n", 1))
        self.req_s = float(p.get("req_s", 2))
        self.yield_min_speed = float(p.get("yield_min_speed", 0.015))
        self._wait_since: float | None = None
        self._demand_active = False
        self._occupied = False
        self._yield_reported: set[int] = set()

    def _crossed_stop_line(self, t: Track) -> bool:
        if self.stop_line is None or len(t.trail) < 2:
            return False
        (_, x0, y0), (_, x1, y1) = t.trail[-2], t.trail[-1]
        p1, q1 = self.stop_line.points[0], self.stop_line.points[1]
        if not segments_intersect(
                (x0, y0), (x1, y1), (p1[0], p1[1]), (q1[0], q1[1])):
            return False
        direction = str(self.stop_line.attrs.get("direction", "left"))
        if direction == "left" and not (x0 >= p1[0] >= x1):
            return False
        if direction == "right" and not (x0 <= p1[0] <= x1):
            return False
        if self.lane is not None and not point_in_polygon(
                (x0, y0), self.lane.points):
            return False
        return True

    @staticmethod
    def _speed(t: Track) -> float:
        (t0, x0, y0), (t1, x1, y1) = t.trail[-2], t.trail[-1]
        dt = max(t1 - t0, 1e-6)
        return (((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5) / dt

    def update(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        hits: list[RuleHit] = []
        waiting = 0
        occupying = 0
        for t in tracks:
            if t.cls is not ObjClass.PERSON:
                continue
            foot = t.det.foot
            if self.waiting and point_in_polygon(foot, self.waiting.points):
                waiting += 1
            if self.zebra and point_in_polygon(foot, self.zebra.points):
                occupying += 1

        # 过街需求：候行人数与持续时间门限
        if waiting >= self.req_n:
            if self._wait_since is None:
                self._wait_since = ts
            if not self._demand_active and ts - self._wait_since >= self.req_s:
                self._demand_active = True
                hits.append(RuleHit("demand_on", ts, Severity.INFO, {
                    "junction_id": self.junction_id, "approach_id": self.approach_id,
                    "req_type": "ped_cross", "ttl_ms": self.ttl_ms,
                    "quality": {"waiting": waiting},
                }))
        else:
            self._wait_since = None
            if self._demand_active:
                self._demand_active = False
                hits.append(RuleHit("demand_off", ts, Severity.INFO, {
                    "junction_id": self.junction_id, "approach_id": self.approach_id,
                }))

        # 斑马线占用状态变化（行人占用须单独上报，供信号机保留保护时间）
        occ = occupying > 0
        if occ != self._occupied:
            self._occupied = occ
            hits.append(RuleHit("occupancy", ts, Severity.INFO, {
                "occupied": occ, "count": occupying, "zone_id":
                self.zebra.zone_id if self.zebra else "",
            }))

        # 疑似未让行：斑马线有行人占用时，车辆越过停止线
        if occupying > 0:
            for t in tracks:
                if t.cls is not ObjClass.VEHICLE:
                    continue
                if t.track_id in self._yield_reported:
                    continue
                if not self._crossed_stop_line(t):
                    continue
                speed = self._speed(t)
                if speed < self.yield_min_speed:
                    continue  # 停车让行
                self._yield_reported.add(t.track_id)
                hits.append(RuleHit("event_new", ts, Severity.WARN, {
                    "key": f"F03:yield:{t.track_id}", "track_id": t.track_id,
                    "zone_id": self.stop_line.zone_id if self.stop_line else "",
                    "candidate": True, "reason": "ped_on_zebra",
                    "quality": {"ped_on_zebra": occupying, "speed": round(speed, 3)},
                }))
        return hits
