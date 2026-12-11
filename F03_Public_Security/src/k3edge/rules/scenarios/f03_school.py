"""F03 校门护学与车辆让行检测。

覆盖：
- 学校作息日历（工作日、节假日、临时教学日、普通时段和放学警示时段）；
- 候行 2 秒普通请求、5 人持续 3 秒升级请求；
- 行人候行/进入/占用/离开状态；
- 多车道、停止线和冲突区关联的疑似未让行判断；
- 遮挡、抖动、排队、人工接管等不确定性标记；
- 人工过街请求和人工接管状态。

边界：只输出疑似事件，不做自动处罚；黄闪仅作为向已批准信号/警示设施的
需求，不直接驱动灯色。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from ...config.models import ScenarioCfg, ZoneCfg
from ...domain import ObjClass, Severity, Track, iso_from_ts
from ..engine import RuleHit
from ..geometry import point_in_polygon, segments_intersect


def _minutes(value: str) -> int:
    hour, minute = str(value).split(":", 1)
    return int(hour) * 60 + int(minute)


def _zone_lane_id(zone: ZoneCfg, fallback: str) -> str:
    return str(zone.attrs.get("lane_id", zone.zone_id or fallback))


class F03SchoolRule:
    def __init__(self, cfg: ScenarioCfg):
        self.cfg = cfg
        p = cfg.params
        self.waiting_zones = cfg.zones_by_category("waiting")
        self.zebra_zones = cfg.zones_by_category("zebra")
        self.occlusion_zones = cfg.zones_by_category("occlusion")
        self.junction_id = str(p.get("junction_id", "jct-school"))
        self.approach_id = str(p.get("approach_id", "ped"))
        self.warning_approach_id = str(
            p.get("warning_approach_id", "school_warning"))
        self.ttl_ms = int(p.get("ttl_ms", 15000))
        self.req_n = int(p.get("req_n", 1))
        self.req_s = float(p.get("req_s", 2))
        self.esc_n = int(p.get("esc_n", 5))
        self.esc_s = float(p.get("esc_s", 3))
        self.yield_min_speed = float(p.get("yield_min_speed", 0.015))
        self.queue_speed = float(p.get("queue_speed", self.yield_min_speed))
        self.jitter_threshold = float(p.get("jitter_threshold", 0.45))
        self.min_confidence = float(p.get("min_confidence", 0.35))
        self.calendar = dict(p.get("calendar", {}) or {})
        try:
            self._tz = ZoneInfo(str(self.calendar.get(
                "timezone", "Asia/Shanghai")))
        except Exception:
            self._tz = ZoneInfo("Asia/Shanghai")

        lanes = cfg.zones_by_category("vehicle_lane")
        stop_lines = cfg.zones_by_category("stop_line")
        conflicts = cfg.zones_by_category("conflict")
        self.lanes: list[dict] = []
        for index, lane in enumerate(lanes):
            lane_id = _zone_lane_id(lane, f"lane-{index + 1}")
            lane_stops = [
                item for item in stop_lines
                if _zone_lane_id(item, "") == lane_id
            ]
            lane_conflicts = [
                item for item in conflicts
                if _zone_lane_id(item, "") == lane_id
            ]
            stop = (lane_stops or
                    (stop_lines[:1] if len(lanes) == 1 else []))
            conflict = (lane_conflicts or
                        (conflicts[:1] if len(lanes) == 1 else []))
            self.lanes.append({
                "lane_id": lane_id,
                "zone": lane,
                "stop_line": stop[0] if stop else None,
                "conflict": conflict[0] if conflict else None,
            })

        self._wait_since: float | None = None
        self._escalate_since: float | None = None
        self._demand_active = False
        self._demand_level = ""
        self._warning_active = False
        self._occupancy_count = 0
        self._occupancy_group = 0
        self._waiting_tracks: set[int] = set()
        self._crossing_tracks: set[int] = set()
        self._yield_reported: set[tuple[int, int]] = set()
        self._yield_reported_group = 0
        self._manual_takeover = False
        self._manual_operator = ""
        self._timeline: deque[dict] = deque(maxlen=120)
        self.calendar_state = self._calendar_state(0.0)

    # ---------------- 学校日历 ----------------

    def update_calendar(self, calendar: dict) -> None:
        """Hot-apply a validated calendar without resetting track state."""
        self.calendar = dict(calendar)
        self._wait_since = None
        self._escalate_since = None
        try:
            self._tz = ZoneInfo(str(self.calendar.get(
                "timezone", "Asia/Shanghai")))
        except Exception:
            self._tz = ZoneInfo("Asia/Shanghai")
        self.calendar_state = self._calendar_state(
            datetime.now(tz=self._tz).timestamp())

    def _period_bounds(self, ts: float, start_s: str,
                       end_s: str) -> tuple[float, float, float] | None:
        local = datetime.fromtimestamp(ts, self._tz)
        for offset in (-1, 0):
            day = local.date() + timedelta(days=offset)
            start = datetime.combine(
                day, time.min, tzinfo=self._tz) + timedelta(
                    minutes=_minutes(start_s))
            end = datetime.combine(
                day, time.min, tzinfo=self._tz) + timedelta(
                    minutes=_minutes(end_s))
            if end <= start:
                end += timedelta(days=1)
            if start.timestamp() <= ts < end.timestamp():
                return start.timestamp(), end.timestamp(), start.timestamp()
        return None

    def _calendar_state(self, ts: float) -> dict:
        if not self.calendar:
            return {
                "active": True, "warning": False, "periods": ["always"],
                "warning_end_ts": None, "date": "",
            }
        local = datetime.fromtimestamp(ts, self._tz)
        date_text = local.date().isoformat()
        temporary = set(str(x) for x in
                        self.calendar.get("temporary_school_days", []) or [])
        holidays = set(str(x) for x in
                       self.calendar.get("holidays", []) or [])
        date_override = next((
            item for item in self.calendar.get("date_overrides", []) or []
            if isinstance(item, dict)
            and str(item.get("date", "")) == date_text
        ), None)
        workdays = {
            int(x) for x in self.calendar.get("workdays", [1, 2, 3, 4, 5])
        }
        if date_override is not None:
            school_day = bool(date_override.get("school_day", True))
        else:
            school_day = date_text in temporary or (
                date_text not in holidays and local.isoweekday() in workdays)
        if not school_day:
            return {
                "active": False, "warning": False, "periods": [],
                "warning_end_ts": None, "date": date_text,
            }

        active = False
        warning_end = None
        names = []
        periods = (
            date_override.get("periods", self.calendar.get("periods", []))
            if date_override is not None else self.calendar.get("periods", [])
        )
        for index, raw in enumerate(periods or []):
            if not isinstance(raw, dict):
                continue
            bounds = self._period_bounds(
                ts, str(raw.get("start", "00:00")),
                str(raw.get("end", "23:59")))
            if bounds is None:
                continue
            _, end_ts, _ = bounds
            crossing = bool(raw.get("crossing", True))
            warning = bool(raw.get("warning", False))
            if not crossing and not warning:
                continue
            active = active or crossing
            names.append(str(raw.get(
                "name", raw.get("id", f"period-{index + 1}"))))
            if warning:
                warning_end = max(warning_end or end_ts, end_ts)
        return {
            "active": active,
            "warning": warning_end is not None,
            "periods": names,
            "warning_end_ts": warning_end,
            "date": date_text,
        }

    # ---------------- 轨迹与关联 ----------------

    @staticmethod
    def _speed(t: Track) -> float:
        if len(t.trail) < 2:
            return 0.0
        (t0, x0, y0), (t1, x1, y1) = t.trail[-2], t.trail[-1]
        dt = max(t1 - t0, 1e-6)
        return (((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5) / dt

    def _speed_jitter(self, t: Track) -> float:
        speeds = []
        for left, right in zip(t.trail[-5:-1], t.trail[-4:]):
            dt = max(right[0] - left[0], 1e-6)
            speeds.append(
                (((right[1] - left[1]) ** 2
                  + (right[2] - left[2]) ** 2) ** 0.5) / dt)
        if len(speeds) < 2:
            return 0.0
        mean = sum(speeds) / len(speeds)
        if mean <= 1e-6:
            return 0.0
        variance = sum((item - mean) ** 2 for item in speeds) / len(speeds)
        return (variance ** 0.5) / mean

    def _crossed_stop_line(self, t: Track, lane: dict) -> bool:
        stop = lane.get("stop_line")
        if stop is None or len(t.trail) < 2:
            return False
        (_, x0, y0), (_, x1, y1) = t.trail[-2], t.trail[-1]
        if not point_in_polygon((x0, y0), lane["zone"].points):
            return False
        p1, q1 = stop.points[0], stop.points[1]
        if not segments_intersect(
                (x0, y0), (x1, y1), (p1[0], p1[1]), (q1[0], q1[1])):
            return False
        direction = str(stop.attrs.get(
            "direction", lane["zone"].attrs.get("direction", "left")))
        if direction == "left" and not (x0 >= p1[0] >= x1):
            return False
        if direction == "right" and not (x0 <= p1[0] <= x1):
            return False
        return True

    def _vehicle_lane(self, t: Track) -> dict | None:
        if len(t.trail) < 2:
            return None
        previous = t.trail[-2]
        for lane in self.lanes:
            if point_in_polygon((previous[1], previous[2]),
                                lane["zone"].points):
                return lane
        return None

    def _people_in_conflict(
            self, tracks: list[Track], lane: dict) -> list[int]:
        conflict = lane.get("conflict")
        if conflict is None:
            return [
                t.track_id for t in tracks
                if t.cls is ObjClass.PERSON
                and any(point_in_polygon(t.det.foot, zone.points)
                        for zone in self.zebra_zones)
            ]
        return [
            t.track_id for t in tracks
            if t.cls is ObjClass.PERSON
            and point_in_polygon(t.det.foot, conflict.points)
        ]

    def _in_occlusion_zone(self, t: Track) -> bool:
        if not self.occlusion_zones:
            return False
        points = [(p[1], p[2]) for p in t.trail[-2:]]
        return any(
            point_in_polygon(point, zone.points)
            for zone in self.occlusion_zones for point in points)

    # ---------------- 外部控制 ----------------

    def set_manual_takeover(self, active: bool, operator: str = "") -> dict:
        self._manual_takeover = bool(active)
        self._manual_operator = str(operator) if active else ""
        self._wait_since = None
        self._escalate_since = None
        if active:
            self._demand_active = False
            self._demand_level = ""
        self._timeline.append({
            "ts": iso_from_ts(datetime.now().timestamp()),
            "kind": "manual_takeover",
            "active": self._manual_takeover,
            "operator": self._manual_operator,
        })
        return self.snapshot(datetime.now().timestamp())

    def record_manual_request(self, operator: str, action: str,
                              request_id: str = "") -> None:
        self._timeline.append({
            "ts": iso_from_ts(datetime.now().timestamp()),
            "kind": "manual_crossing",
            "action": action,
            "operator": str(operator),
            "request_id": request_id,
        })

    def reset(self, ts: float, reason: str = "source_reset") -> list[RuleHit]:
        """Clear transient tracks and cancel active signal demands."""
        hits = []
        if self._demand_active:
            hits.append(RuleHit("demand_off", ts, Severity.INFO, {
                "junction_id": self.junction_id,
                "approach_id": self.approach_id,
                "reason": reason,
            }))
        if self._warning_active:
            hits.append(RuleHit("warning_off", ts, Severity.INFO, {
                "junction_id": self.junction_id,
                "approach_id": self.warning_approach_id,
                "reason": reason,
            }))
        self._wait_since = None
        self._escalate_since = None
        self._demand_active = False
        self._demand_level = ""
        self._warning_active = False
        self._occupancy_count = 0
        self._waiting_tracks.clear()
        self._crossing_tracks.clear()
        self._yield_reported.clear()
        self._yield_reported_group = self._occupancy_group
        self._timeline.append({
            "ts": iso_from_ts(datetime.now().timestamp()),
            "kind": "rule_reset",
            "reason": reason,
        })
        return hits

    def snapshot(self, ts: float) -> dict:
        calendar = self._calendar_state(ts)
        return {
            "camera_id": self.cfg.camera_id,
            "calendar": calendar,
            "waiting": len(self._waiting_tracks),
            "occupying": len(self._crossing_tracks),
            "demand_active": self._demand_active,
            "demand_level": self._demand_level,
            "warning_active": self._warning_active,
            "manual_takeover": self._manual_takeover,
            "manual_operator": self._manual_operator,
            "lanes": [lane["lane_id"] for lane in self.lanes],
            "timeline": list(self._timeline)[-30:],
        }

    # ---------------- 状态机 ----------------

    def _remember(self, hits: list[RuleHit]) -> None:
        for hit in hits:
            if hit.kind not in (
                    "pedestrian_state", "occupancy", "demand_on",
                    "demand_escalate", "demand_off", "warning_on",
                    "warning_off"):
                continue
            payload = {
                key: value for key, value in hit.payload.items()
                if key in ("track_id", "state", "change", "count",
                           "previous_count", "occupied", "level",
                           "zone_id", "periods", "group_id")
            }
            self._timeline.append({
                "ts": iso_from_ts(hit.ts), "kind": hit.kind, **payload,
            })

    def _pedestrian_states(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        hits = []
        waiting = {
            t.track_id for t in tracks
            if t.cls is ObjClass.PERSON
            and any(point_in_polygon(t.det.foot, z.points)
                    for z in self.waiting_zones)
        }
        crossing = {
            t.track_id for t in tracks
            if t.cls is ObjClass.PERSON
            and any(point_in_polygon(t.det.foot, z.points)
                    for z in self.zebra_zones)
        }
        for track_id in sorted(waiting - self._waiting_tracks):
            hits.append(RuleHit("pedestrian_state", ts, Severity.INFO, {
                "track_id": track_id, "state": "waiting",
                "change": "enter",
                "zone_id": self.waiting_zones[0].zone_id
                if self.waiting_zones else "",
            }))
        for track_id in sorted(self._waiting_tracks - waiting):
            hits.append(RuleHit("pedestrian_state", ts, Severity.INFO, {
                "track_id": track_id, "state": "waiting",
                "change": "leave",
                "zone_id": self.waiting_zones[0].zone_id
                if self.waiting_zones else "",
            }))
        for track_id in sorted(crossing - self._crossing_tracks):
            hits.append(RuleHit("pedestrian_state", ts, Severity.INFO, {
                "track_id": track_id, "state": "crossing",
                "change": "enter",
                "zone_id": self.zebra_zones[0].zone_id
                if self.zebra_zones else "",
            }))
        for track_id in sorted(self._crossing_tracks - crossing):
            hits.append(RuleHit("pedestrian_state", ts, Severity.INFO, {
                "track_id": track_id, "state": "crossing",
                "change": "leave",
                "zone_id": self.zebra_zones[0].zone_id
                if self.zebra_zones else "",
            }))
        self._waiting_tracks = waiting
        self._crossing_tracks = crossing
        return hits

    def _occupancy_hit(self, ts: float, entering: int,
                       leaving: int) -> RuleHit | None:
        count = len(self._crossing_tracks)
        if count == self._occupancy_count and not entering and not leaving:
            return None
        previous = self._occupancy_count
        if previous == 0 and count > 0:
            self._occupancy_group += 1
        self._occupancy_count = count
        return RuleHit("occupancy", ts, Severity.INFO, {
            "occupied": count > 0,
            "count": count,
            "previous_count": previous,
            "entering": entering,
            "leaving": leaving,
            "group_id": f"crossing-{self._occupancy_group}",
            "zone_id": self.zebra_zones[0].zone_id
            if self.zebra_zones else "",
        })

    def _demand_hits(self, ts: float, waiting: int,
                     calendar: dict) -> list[RuleHit]:
        hits = []
        if not calendar["active"] or self._manual_takeover:
            self._wait_since = None
            self._escalate_since = None
            if self._demand_active:
                self._demand_active = False
                self._demand_level = ""
                hits.append(RuleHit(
                    "demand_off", ts, Severity.INFO, {
                        "junction_id": self.junction_id,
                        "approach_id": self.approach_id,
                        "reason": "manual_takeover"
                        if self._manual_takeover else "outside_schedule",
                    }))
            return hits

        if waiting >= self.req_n:
            if self._wait_since is None:
                self._wait_since = ts
            if not self._demand_active and ts - self._wait_since >= self.req_s:
                self._demand_active = True
                self._demand_level = "normal"
                hits.append(RuleHit("demand_on", ts, Severity.INFO, {
                    "junction_id": self.junction_id,
                    "approach_id": self.approach_id,
                    "req_type": "ped_cross",
                    "ttl_ms": self.ttl_ms,
                    "level": "normal",
                    "quality": {
                        "waiting": waiting,
                        "req_n": self.req_n,
                        "req_s": self.req_s,
                        "periods": calendar["periods"],
                    },
                }))
            if waiting >= self.esc_n:
                if self._escalate_since is None:
                    self._escalate_since = ts
                if (self._demand_active
                        and self._demand_level != "escalated"
                        and ts - self._escalate_since >= self.esc_s):
                    self._demand_level = "escalated"
                    hits.append(RuleHit(
                        "demand_escalate", ts, Severity.WARN, {
                            "junction_id": self.junction_id,
                            "approach_id": self.approach_id,
                            "req_type": "ped_cross",
                            "ttl_ms": self.ttl_ms,
                            "level": "escalated",
                            "quality": {
                                "waiting": waiting,
                                "esc_n": self.esc_n,
                                "esc_s": self.esc_s,
                                "periods": calendar["periods"],
                            },
                        }))
            else:
                self._escalate_since = None
        else:
            self._wait_since = None
            self._escalate_since = None
            if self._demand_active:
                self._demand_active = False
                self._demand_level = ""
                hits.append(RuleHit("demand_off", ts, Severity.INFO, {
                    "junction_id": self.junction_id,
                    "approach_id": self.approach_id,
                    "reason": "waiting_cleared",
                }))
        return hits

    def _warning_hits(self, ts: float, calendar: dict) -> list[RuleHit]:
        hits = []
        want = bool(calendar["warning"])
        if want and not self._warning_active:
            end_ts = calendar.get("warning_end_ts") or (ts + 60)
            ttl_ms = max(1000, int((float(end_ts) - ts) * 1000))
            self._warning_active = True
            hits.append(RuleHit("warning_on", ts, Severity.INFO, {
                "junction_id": self.junction_id,
                "approach_id": self.warning_approach_id,
                "req_type": "school_warning",
                "ttl_ms": ttl_ms,
                "periods": calendar["periods"],
            }))
        elif not want and self._warning_active:
            self._warning_active = False
            hits.append(RuleHit("warning_off", ts, Severity.INFO, {
                "junction_id": self.junction_id,
                "approach_id": self.warning_approach_id,
                "reason": "warning_period_ended",
            }))
        return hits

    def _yield_hits(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        hits = []
        if not self._crossing_tracks:
            return hits
        group_number = self._occupancy_group
        if group_number != self._yield_reported_group:
            self._yield_reported.clear()
            self._yield_reported_group = group_number
        group_id = f"crossing-{group_number}"
        for track in tracks:
            if track.cls is not ObjClass.VEHICLE:
                continue
            report_key = (group_number, track.track_id)
            if report_key in self._yield_reported:
                continue
            lane = self._vehicle_lane(track)
            if lane is None or not self._crossed_stop_line(track, lane):
                continue
            conflict_ids = self._people_in_conflict(tracks, lane)
            if not conflict_ids:
                continue
            conflict = lane.get("conflict")
            if conflict is not None and not point_in_polygon(
                    track.det.foot, conflict.points):
                continue
            speed = self._speed(track)
            if speed < self.yield_min_speed:
                continue

            reasons = []
            if self._manual_takeover:
                reasons.append("manual_takeover")
            if track.coast > 0 or track.det.conf < self.min_confidence:
                reasons.append("occlusion_or_low_confidence")
            if self._in_occlusion_zone(track):
                reasons.append("occlusion_zone")
            jitter = self._speed_jitter(track)
            if jitter > self.jitter_threshold:
                reasons.append("track_jitter")
            if len(track.trail) >= 3:
                (_, xa, ya), (t_prev, xb, yb) = (
                    track.trail[-3], track.trail[-2])
                prior_dt = max(t_prev - track.trail[-3][0], 1e-6)
                prior_speed = (
                    ((xb - xa) ** 2 + (yb - ya) ** 2) ** 0.5) / prior_dt
                if prior_speed < self.queue_speed:
                    reasons.append("from_queue")
            self._yield_reported.add(report_key)
            hits.append(RuleHit("event_new", ts, Severity.WARN, {
                "key": f"F03:yield:{group_id}:{track.track_id}",
                "track_id": track.track_id,
                "zone_id": (lane.get("conflict") or lane["zone"]).zone_id,
                "lane_id": lane["lane_id"],
                "group_id": group_id,
                "candidate": True,
                "reason": "ped_on_zebra",
                "uncertain": bool(reasons),
                "review_reasons": reasons,
                "quality": {
                    "ped_on_zebra": len(self._crossing_tracks),
                    "ped_in_conflict": len(conflict_ids),
                    "speed": round(speed, 3),
                    "speed_jitter": round(jitter, 3),
                    "manual_takeover": self._manual_takeover,
                },
            }))
        return hits

    def update(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        self.calendar_state = self._calendar_state(ts)
        state_hits = self._pedestrian_states(ts, tracks)
        crossing_enter = sum(
            1 for hit in state_hits
            if hit.payload.get("state") == "crossing"
            and hit.payload.get("change") == "enter")
        crossing_leave = sum(
            1 for hit in state_hits
            if hit.payload.get("state") == "crossing"
            and hit.payload.get("change") == "leave")
        hits = list(state_hits)
        occupancy = self._occupancy_hit(
            ts, crossing_enter, crossing_leave)
        if occupancy is not None:
            hits.append(occupancy)
        hits.extend(self._demand_hits(
            ts, len(self._waiting_tracks), self.calendar_state))
        hits.extend(self._warning_hits(ts, self.calendar_state))
        hits.extend(self._yield_hits(ts, tracks))
        self._remember(hits)
        timeline = list(self._timeline)[-30:]
        for hit in hits:
            if hit.kind == "event_new":
                hit.payload["timeline"] = timeline
        return hits
