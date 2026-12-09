"""F02 主干道翻越护栏预警。

轨迹序列状态机：在 A 侧 → 进入护栏带(疑似) → 从 B 侧离开(确认)。
合法开口内穿行直接过滤；回到原侧则疑似结束。
遮挡区：轨迹在遮挡区内时几何证据不完整，确认降级为待复核而非直接确认。
关联键 = 轨迹 ID（同一轨迹只产生一个事件，疑似升级为同一事件）。
"""
from __future__ import annotations

from dataclasses import dataclass

from ...config.models import ScenarioCfg
from ...domain import ObjClass, PoseObservation, Severity, Track
from ..engine import RuleHit
from ..geometry import point_in_polygon

_S_NONE, _S_SIDE, _S_IN_BAND = 0, 1, 2


@dataclass
class _CrossingState:
    phase: int = _S_NONE
    origin: str = ""
    segment_id: str = ""
    event_key: str = ""
    entered_at: float = 0.0
    suppressed: bool = False
    occluded: bool = False
    pose_samples: int = 0
    pose_best_score: float = 0.0
    pose_strong: bool = False
    pose_last_ts: float = 0.0


class F02FenceRule:
    def __init__(self, cfg: ScenarioCfg):
        self.cfg = cfg
        role_zones = {
            role: cfg.zones_by_category(role)
            for role in ("side_a", "fence_band", "side_b")
        }
        if any(len(zones) > 1 and any(
                not str(zone.attrs.get("segment_id", "")).strip()
                for zone in zones)
               for zones in role_zones.values()):
            raise ValueError(
                "F02 多护栏段配置时，side_a/fence_band/side_b 必须设置匹配的 "
                "attrs.segment_id")
        self.segments: dict[str, dict[str, object]] = {}
        for role, zones in role_zones.items():
            for zone in zones:
                segment_id = str(
                    zone.attrs.get("segment_id", "") or "default").strip()
                group = self.segments.setdefault(segment_id, {})
                if role in group:
                    raise ValueError(
                        f"F02 护栏段 {segment_id} 存在重复 {role} 区域")
                group[role] = zone
        for segment_id, group in self.segments.items():
            missing = set(("side_a", "fence_band", "side_b")) - set(group)
            if missing:
                raise ValueError(
                    f"F02 护栏段 {segment_id} 缺少区域: "
                    f"{', '.join(sorted(missing))}")
        self.openings = [
            z for z in cfg.zones_by_category("opening")
            if z.attrs.get("opening", True)
        ]
        self.openings += [
            z for z in cfg.zones
            if z.attrs.get("opening", False)
            and all(zone is not z for zone in self.openings)
        ]
        self.occlusions = cfg.zones_by_category("occlusion")
        self.occlusions += [
            z for z in cfg.zones
            if z.attrs.get("occlusion", False)
            and all(zone is not z for zone in self.occlusions)
        ]
        self.dedupe_window_s = max(0.0, float(
            cfg.params.get("dedupe_window_s",
                          cfg.params.get("cooldown_s", 5.0))))
        self.occlusion_grace_s = max(
            0.0, float(cfg.params.get("occlusion_grace_s", 0.8)))
        self.band_timeout_s = max(
            0.0, float(cfg.params.get("band_timeout_s", 15.0)))
        self.pose_required = bool(cfg.params.get("pose_required", True))
        self.pose_keypoint_conf = float(
            cfg.params.get("pose_keypoint_conf", 0.5))
        self.pose_required_points = int(
            cfg.params.get("pose_required_lower_body_points", 4))
        self._state: dict[int, _CrossingState] = {}
        self._last_event_ts: dict[tuple[str, int], float] = {}

    @staticmethod
    def _zone_segment(zone) -> str | None:
        value = str(zone.attrs.get("segment_id", "") or "").strip()
        return value or None

    def _loc(self, foot: tuple[float, float],
             preferred_segment: str = "") -> tuple[str, str]:
        openings = [
            zone for zone in self.openings
            if (not self._zone_segment(zone)
                or not preferred_segment
                or self._zone_segment(zone) == preferred_segment)
        ]
        if any(point_in_polygon(foot, zone.points) for zone in openings):
            return "opening", preferred_segment

        for role in ("fence_band", "side_a", "side_b"):
            matches = []
            for segment_id, group in self.segments.items():
                if preferred_segment and segment_id != preferred_segment:
                    continue
                zone = group[role]
                if point_in_polygon(foot, zone.points):
                    matches.append(segment_id)
            if len(matches) == 1:
                return {
                    "fence_band": "band",
                    "side_a": "a",
                    "side_b": "b",
                }[role], matches[0]
            if len(matches) > 1:
                return "ambiguous", ""
        return "out", ""

    def _in_occlusion(self, foot: tuple[float, float],
                      segment_id: str) -> bool:
        return any(
            (not self._zone_segment(zone)
             or self._zone_segment(zone) == segment_id)
            and point_in_polygon(foot, zone.points)
            for zone in self.occlusions
        )

    @staticmethod
    def _event_key(track_id: int, segment_id: str) -> str:
        return (f"F02:{track_id}" if segment_id == "default"
                else f"F02:{segment_id}:{track_id}")

    @staticmethod
    def _direction(origin: str) -> str:
        return f"{origin}_to_{'b' if origin == 'a' else 'a'}"

    def _review_hit(self, ts: float, track_id: int,
                    state: _CrossingState, reason: str) -> RuleHit:
        self._last_event_ts[(state.segment_id, track_id)] = ts
        return RuleHit("event_escalate", ts, Severity.WARN, {
            "key": state.event_key,
            "track_id": track_id,
            "segment_id": state.segment_id,
            "candidate": False,
            "review_required": True,
            "review_reason": reason,
            "direction": self._direction(state.origin),
            **self._pose_payload(state),
        })

    def _expire_dedupe(self, ts: float) -> None:
        for key, event_ts in list(self._last_event_ts.items()):
            if ts - event_ts > self.dedupe_window_s:
                self._last_event_ts.pop(key, None)

    def pose_candidates(self, tracks: list[Track]) -> list[Track]:
        """仅返回已进入或即将进入护栏带的人员，供 App 限频姿态推理。"""
        candidates = []
        for track in tracks:
            if track.cls is not ObjClass.PERSON or track.coast > 0:
                continue
            state = self._state.get(track.track_id)
            if state and state.phase == _S_IN_BAND:
                candidates.append(track)
                continue
            if state and state.phase == _S_SIDE:
                loc, segment_id = self._loc(
                    track.det.foot, state.segment_id)
                if loc == "band" and segment_id == state.segment_id:
                    candidates.append(track)
        return candidates

    def _record_pose(self, state: _CrossingState,
                     pose: PoseObservation | None) -> None:
        if pose is None or pose.ts <= state.pose_last_ts:
            return
        state.pose_last_ts = pose.ts
        state.pose_samples += 1
        state.pose_best_score = max(state.pose_best_score, pose.score)
        reliable = []
        for index in range(11, min(17, len(pose.keypoints))):
            point = pose.keypoints[index]
            if len(point) >= 3 and float(point[2]) >= self.pose_keypoint_conf:
                reliable.append((float(point[0]), float(point[1])))
        if len(reliable) < self.pose_required_points:
            return
        locations = {
            self._loc(point, state.segment_id)[0] for point in reliable
        }
        state.pose_strong = state.pose_strong or (
            ("a" in locations and "b" in locations)
            or ("band" in locations
                and ("a" in locations or "b" in locations)))

    @staticmethod
    def _pose_payload(state: _CrossingState) -> dict:
        return {
            "pose_samples": state.pose_samples,
            "pose_best_score": round(state.pose_best_score, 4),
            "pose_crossing_evidence": state.pose_strong,
        }

    def update(self, ts: float, tracks: list[Track],
               poses: dict[int, PoseObservation] | None = None) -> list[RuleHit]:
        hits: list[RuleHit] = []
        poses = poses or {}
        alive = set()
        self._expire_dedupe(ts)
        for t in tracks:
            if t.cls is not ObjClass.PERSON:
                continue
            alive.add(t.track_id)
            state = self._state.get(t.track_id)

            # Keep the crossing state during a brief tracker coast. A missing
            # observation in the fence band is uncertain evidence, not an
            # immediate completed crossing.
            if t.coast > 0:
                if state is None:
                    continue
                gap_s = max(0.0, ts - t.last_seen)
                if state.phase == _S_IN_BAND:
                    state.occluded = True
                    if gap_s >= self.occlusion_grace_s:
                        if not state.suppressed:
                            hits.append(self._review_hit(
                                ts, t.track_id, state,
                                "track_lost_during_crossing"))
                        self._state.pop(t.track_id, None)
                elif gap_s >= self.occlusion_grace_s:
                    self._state.pop(t.track_id, None)
                continue

            preferred = (
                state.segment_id
                if state and state.phase == _S_IN_BAND else "")
            loc, segment_id = self._loc(t.det.foot, preferred)
            if loc == "opening":
                if (state and state.phase == _S_IN_BAND
                        and not state.suppressed):
                    hits.append(RuleHit("event_close", ts, Severity.INFO, {
                        "key": state.event_key,
                        "track_id": t.track_id,
                        "segment_id": state.segment_id,
                        "reason": "legal_opening",
                        "direction": self._direction(state.origin),
                    }))
                self._state.pop(t.track_id, None)
                continue

            if state is None or state.phase == _S_NONE:
                if loc in ("a", "b"):
                    self._state[t.track_id] = _CrossingState(
                        phase=_S_SIDE, origin=loc, segment_id=segment_id)
                continue

            if loc == "ambiguous":
                if state.phase == _S_IN_BAND:
                    state.occluded = True
                continue
            if self._in_occlusion(t.det.foot, state.segment_id):
                state.occluded = True

            if state.phase == _S_SIDE:
                if loc == "band" and segment_id == state.segment_id:
                    event_key = self._event_key(
                        t.track_id, state.segment_id)
                    dedupe_key = (state.segment_id, t.track_id)
                    last_event_ts = self._last_event_ts.get(dedupe_key)
                    state.phase = _S_IN_BAND
                    state.event_key = event_key
                    state.entered_at = ts
                    state.suppressed = (
                        last_event_ts is not None
                        and ts - last_event_ts <= self.dedupe_window_s)
                    self._record_pose(state, poses.get(t.track_id))
                    if not state.suppressed:
                        self._last_event_ts[dedupe_key] = ts
                        band = self.segments[state.segment_id]["fence_band"]
                        hits.append(RuleHit("event_new", ts, Severity.WARN, {
                            "key": event_key,
                            "track_id": t.track_id,
                            "segment_id": state.segment_id,
                            "zone_id": band.zone_id,
                            "candidate": True,
                            "direction": self._direction(state.origin),
                            **self._pose_payload(state),
                        }))
                elif loc in ("a", "b") and segment_id:
                    # Reset the origin when a person moves to another side or
                    # segment without an observed fence-band transition.
                    state.origin = loc
                    state.segment_id = segment_id
            elif state.phase == _S_IN_BAND:
                self._record_pose(state, poses.get(t.track_id))
                if (self.band_timeout_s > 0
                        and ts - state.entered_at >= self.band_timeout_s):
                    if not state.suppressed:
                        hits.append(self._review_hit(
                            ts, t.track_id, state, "band_dwell_timeout"))
                    self._state.pop(t.track_id, None)
                    continue
                destination = "b" if state.origin == "a" else "a"
                if loc == destination and segment_id == state.segment_id:
                    if not state.suppressed:
                        pose_review = (
                            self.pose_required and not state.pose_strong)
                        review = state.occluded or pose_review
                        review_reason = (
                            "occluded_exit" if state.occluded
                            else "pose_low_confidence"
                            if state.pose_samples
                            else "pose_unavailable")
                        hits.append(RuleHit(
                            "event_escalate", ts,
                            Severity.WARN if review else Severity.CRITICAL, {
                                "key": state.event_key,
                                "track_id": t.track_id,
                                "segment_id": state.segment_id,
                                "candidate": False,
                                "review_required": review,
                                "review_reason": (
                                    review_reason if review else ""),
                                "direction": self._direction(state.origin),
                                **self._pose_payload(state),
                            }))
                        self._last_event_ts[
                            (state.segment_id, t.track_id)] = ts
                    self._state.pop(t.track_id, None)
                elif loc == state.origin and segment_id == state.segment_id:
                    if not state.suppressed:
                        hits.append(RuleHit("event_close", ts, Severity.INFO, {
                            "key": state.event_key,
                            "track_id": t.track_id,
                            "segment_id": state.segment_id,
                            "reason": "aborted",
                            "direction": self._direction(state.origin),
                        }))
                        self._last_event_ts[
                            (state.segment_id, t.track_id)] = ts
                    self._state.pop(t.track_id, None)
        # 清理已消失轨迹
        for tid in list(self._state):
            if tid not in alive:
                state = self._state.pop(tid)
                if (state.phase == _S_IN_BAND
                        and not state.suppressed):
                    hits.append(self._review_hit(
                        ts, tid, state, "track_lost_during_crossing"))
        return hits
