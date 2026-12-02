"""F01 公共区域人员聚集预警。

每个监测区/排队区独立计数和独立状态机；排除区统一过滤。支持启用时段、
面积密度估算和低置信度标记。边界：只产出 RuleHit，事件 ID 由 app 关联。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from ...config.models import ScenarioCfg, ZoneCfg
from ...domain import ObjClass, Track
from ..engine import CountDurationRule, RuleHit
from ..geometry import box_polygon_overlap_ratio, point_in_polygon

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _clock_minutes(value: str) -> int:
    hour, minute = str(value).split(":", 1)
    return int(hour) * 60 + int(minute)


def _time_allowed(ts: float, params: dict) -> bool:
    windows = params.get("active_windows")
    if not windows:
        start = params.get("active_start")
        end = params.get("active_end")
        if not start or not end:
            return True
        windows = [{"start": start, "end": end}]
    if not isinstance(windows, list):
        return True
    now = datetime.fromtimestamp(ts, _SHANGHAI)
    minute = now.hour * 60 + now.minute
    for window in windows:
        if isinstance(window, dict):
            start_text = str(window.get("start", "00:00"))
            end_text = str(window.get("end", "23:59"))
        elif isinstance(window, str) and "-" in window:
            start_text, end_text = window.split("-", 1)
        else:
            continue
        start = _clock_minutes(start_text)
        end = _clock_minutes(end_text)
        if start <= end:
            if start <= minute < end:
                return True
        elif minute >= start or minute < end:
            return True
    return False


class F01GatheringRule:
    def __init__(self, cfg: ScenarioCfg):
        self.cfg = cfg
        self.params = dict(cfg.params)
        area_zones = [z for z in cfg.zones if z.kind in ("polygon", "rect")]
        self.excludes = [
            z for z in area_zones
            if z.attrs.get("exclude", False)
            or z.attrs.get("category") == "exclude"
        ]
        self.watch = [
            z for z in area_zones
            if z.attrs.get("category", "watch") == "watch"
            and z not in self.excludes
        ]
        self.queue = [
            z for z in area_zones
            if z.attrs.get("category") == "queue"
            and z not in self.excludes
        ]
        self._watch_runtime = [
            {"zone": zone, "core": self._rule(zone, ""), "peak": 0}
            for zone in self.watch
        ]
        self._queue_runtime = [
            {"zone": zone, "core": self._rule(zone, "queue_"), "peak": 0}
            for zone in self.queue
        ]
        # 保持旧代码/测试读取 core/queue_core 的兼容性。
        self.core = self._watch_runtime[0]["core"] if self._watch_runtime else \
            self._rule(ZoneCfg("", "polygon", []), "")
        self.queue_core = self._queue_runtime[0]["core"] if self._queue_runtime else \
            self._rule(ZoneCfg("", "polygon", []), "queue_")
        self.peak = 0
        self.queue_peak = 0

    def _value(self, zone: ZoneCfg, prefix: str, name: str, default):
        if name in zone.attrs:
            return zone.attrs[name]
        return self.params.get(prefix + name, self.params.get(name, default))

    def _rule(self, zone: ZoneCfg, prefix: str) -> CountDurationRule:
        return CountDurationRule(
            warn_n=int(self._value(zone, prefix, "warn_n", 20)),
            warn_s=float(self._value(zone, prefix, "warn_s", 10)),
            esc_n=int(self._value(zone, prefix, "esc_n", 30)),
            esc_s=float(self._value(zone, prefix, "esc_s", 15)),
            rec_n=int(self._value(zone, prefix, "rec_n", 15)),
            rec_s=float(self._value(zone, prefix, "rec_s", 20)),
            cooldown_s=float(self._value(zone, prefix, "cooldown_s", 0)),
        )

    def _count(self, tracks: list[Track], zone: ZoneCfg) -> tuple[
            int, float, float, int, int, int, float]:
        count = 0
        confidence = 0.0
        heights = 0.0
        low_confidence_count = 0
        small_person_count = 0
        boxes = []
        default_ratio = float(self.params.get("exclude_overlap_ratio", 0.15))
        confidence_threshold = float(
            self.params.get("low_conf_threshold", 0.35))
        min_height = float(self.params.get(
            "min_person_height",
            self.params.get("min_person_height_ratio", 0.025)))
        for track in tracks:
            if track.cls is not ObjClass.PERSON:
                continue
            foot = track.det.foot
            if any(
                box_polygon_overlap_ratio(
                    (track.det.x, track.det.y,
                     track.det.w, track.det.h), exclude.points)
                >= float(exclude.attrs.get(
                    "exclude_overlap_ratio", default_ratio))
                for exclude in self.excludes
            ):
                continue
            if point_in_polygon(foot, zone.points):
                count += 1
                confidence += track.det.conf
                heights += float(track.det.h)
                boxes.append((track.det.x, track.det.y,
                              track.det.w, track.det.h))
                low_confidence_count += int(
                    float(track.det.conf) < confidence_threshold)
                small_person_count += int(
                    float(track.det.h) < min_height)
        average = confidence / count if count else 0.0
        average_height = heights / count if count else 0.0
        overlap_threshold = float(
            self.params.get("occlusion_overlap_threshold", 0.5))
        overlap_pairs = 0
        max_overlap = 0.0
        boxes.sort(key=lambda box: box[0])
        for index, (x, y, width, height) in enumerate(boxes):
            area = max(0.0, width) * max(0.0, height)
            for other_index in range(index + 1, len(boxes)):
                other_x, other_y, other_width, other_height = boxes[other_index]
                if other_x >= x + max(0.0, width):
                    break
                other_area = max(0.0, other_width) * max(0.0, other_height)
                intersection_width = max(
                    0.0, min(x + width, other_x + other_width)
                    - max(x, other_x))
                intersection_height = max(
                    0.0, min(y + height, other_y + other_height)
                    - max(y, other_y))
                intersection = intersection_width * intersection_height
                denominator = min(area, other_area)
                ratio = intersection / denominator if denominator > 0 else 0.0
                max_overlap = max(max_overlap, ratio)
                if ratio >= overlap_threshold:
                    overlap_pairs += 1
        return (count, average, average_height, low_confidence_count,
                small_person_count, overlap_pairs, max_overlap)

    def _evaluate(self, ts: float, tracks: list[Track], runtime: dict,
                  kind: str) -> RuleHit | None:
        zone = runtime["zone"]
        core = runtime["core"]
        allowed = _time_allowed(ts, dict(self.params, **zone.attrs))
        (count, average, average_height, low_confidence_count,
         small_person_count, overlap_pairs, max_overlap) = (
            self._count(tracks, zone) if allowed
            else (0, 0.0, 0.0, 0, 0, 0, 0.0))
        peak = max(runtime["peak"], count) if core.phase.name != "IDLE" else count
        runtime["peak"] = peak
        hit = core.update(ts, count)
        if hit is None:
            return None
        area = float(zone.attrs.get("area_m2",
                                    self.params.get("area_m2", 0)) or 0)
        threshold = float(self.params.get("low_conf_threshold", 0.35))
        density = round(count / area, 3) if area > 0 else None
        peak_density = round(peak / area, 3) if area > 0 else None
        low_confidence_reasons = []
        if low_confidence_count:
            low_confidence_reasons.append("low_detection_confidence")
        if small_person_count:
            low_confidence_reasons.append("small_person_box")
        if overlap_pairs:
            low_confidence_reasons.append("overlap_occlusion_heuristic")
        if count and average < threshold and not low_confidence_count:
            low_confidence_reasons.append("low_average_confidence")
        hit.payload.update({
            "key": f"F01:{kind}:{zone.zone_id}",
            "zone_id": zone.zone_id,
            "zone_kind": kind,
            "count": count,
            "peak": max(peak, count),
            "density_per_m2": density,
            "peak_density_per_m2": peak_density,
            "quality": {
                "avg_confidence": round(average, 3),
                "avg_person_height": round(average_height, 4),
                "low_confidence": bool(count and low_confidence_reasons),
                "low_confidence_reasons": low_confidence_reasons,
                "low_confidence_count": low_confidence_count,
                "small_person_count": small_person_count,
                "occlusion_overlap_heuristic": True,
                "occlusion_overlap_pairs": overlap_pairs,
                "max_person_box_overlap": round(max_overlap, 3),
            },
        })
        if hit.kind == "event_recover":
            hit.payload["peak"] = peak
            runtime["peak"] = 0
        return hit

    def update(self, ts: float, tracks: list[Track]) -> list[RuleHit]:
        hits = []
        for runtime in self._watch_runtime:
            hit = self._evaluate(ts, tracks, runtime, "watch")
            if hit:
                hits.append(hit)
        for runtime in self._queue_runtime:
            hit = self._evaluate(ts, tracks, runtime, "queue")
            if hit:
                hits.append(hit)
        self.peak = max((item["peak"] for item in self._watch_runtime),
                        default=0)
        self.queue_peak = max(
            (item["peak"] for item in self._queue_runtime), default=0)
        return hits
