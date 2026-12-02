"""F02 主干道翻越护栏预警。

轨迹序列状态机：在 A 侧 → 进入护栏带(疑似) → 从 B 侧离开(确认)。
合法开口内穿行直接过滤；回到原侧则疑似结束。
关联键 = 轨迹 ID（同一轨迹只产生一个事件，疑似升级为同一事件）。
"""
from __future__ import annotations

from ...config.models import ScenarioCfg
from ...domain import ObjClass, Severity, Track
from ..engine import RuleHit
from ..geometry import point_in_polygon

_S_NONE, _S_SIDE_A, _S_IN_BAND = 0, 1, 2


class F02FenceRule:
    def __init__(self, cfg: ScenarioCfg):
        self.cfg = cfg
        self.side_a = cfg.zone_by_category("side_a")
        self.side_b = cfg.zone_by_category("side_b")
        self.band = cfg.zone_by_category("fence_band")
        self.openings = [
            z for z in cfg.zones_by_category("opening")
            if z.attrs.get("opening", True)
        ]
        self.openings += [
            z for z in cfg.zones
            if z.attrs.get("opening", False)
            and all(zone is not z for zone in self.openings)
        ]
        self._state: dict[int, int] = {}
        self._reported: set[int] = set()

    def _loc(self, foot: tuple[float, float]) -> str:
        if any(point_in_polygon(foot, z.points) for z in self.openings):
            return "opening"
        if self.band and point_in_polygon(foot, self.band.points):
            return "band"
        if self.side_a and point_in_polygon(foot, self.side_a.points):
            return "a"
        if self.side_b and point_in_polygon(foot, self.side_b.points):
            return "b"
        return "out"

    def update(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        hits: list[RuleHit] = []
        alive = set()
        for t in tracks:
            if t.cls is not ObjClass.PERSON:
                continue
            alive.add(t.track_id)
            loc = self._loc(t.det.foot)
            st = self._state.get(t.track_id, _S_NONE)

            if loc == "opening":
                # 合法开口：重置，不产生任何事件
                self._state[t.track_id] = _S_NONE
                continue

            if st == _S_NONE and loc == "a":
                self._state[t.track_id] = _S_SIDE_A
            elif st == _S_SIDE_A and loc == "band":
                self._state[t.track_id] = _S_IN_BAND
                if t.track_id not in self._reported:
                    self._reported.add(t.track_id)
                    hits.append(RuleHit("event_new", ts, Severity.WARN, {
                        "key": f"F02:{t.track_id}", "track_id": t.track_id,
                        "zone_id": self.band.zone_id if self.band else "",
                        "candidate": True,
                    }))
            elif st == _S_IN_BAND:
                if loc == "b":
                    hits.append(RuleHit("event_escalate", ts, Severity.CRITICAL, {
                        "key": f"F02:{t.track_id}", "track_id": t.track_id,
                        "candidate": False,
                    }))
                    self._state[t.track_id] = _S_NONE
                elif loc == "a":
                    # 放弃翻越：疑似结束（同一事件关闭）
                    hits.append(RuleHit("event_close", ts, Severity.INFO, {
                        "key": f"F02:{t.track_id}", "track_id": t.track_id,
                        "reason": "aborted",
                    }))
                    self._state[t.track_id] = _S_NONE
        # 清理已消失轨迹
        for tid in list(self._state):
            if tid not in alive:
                del self._state[tid]
        return hits
