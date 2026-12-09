"""Built-in F01/F02/F03 scene templates applied to configuration drafts."""
from __future__ import annotations

import copy

from .versions import get_current_payload, get_draft, save_draft


_TEMPLATES = {
    "f01-gathering-default": {
        "id": "f01-gathering-default",
        "name": "F01 人员聚集默认模板",
        "scenario": "F01",
        "description": "公共区域人员聚集与排队检测基础区域和门限。",
        "requires_zone_calibration": True,
        "zones": [
            {"zone_id": "人员聚集区", "kind": "polygon",
             "points": [[0.08, 0.25], [0.92, 0.25],
                        [0.92, 0.94], [0.08, 0.94]],
             "attrs": {"label": "人员聚集区", "category": "watch"}},
            {"zone_id": "排队区", "kind": "polygon",
             "points": [[0.15, 0.55], [0.55, 0.55],
                        [0.55, 0.94], [0.15, 0.94]],
             "attrs": {"label": "排队区", "category": "queue"}},
            {"zone_id": "边缘排除区", "kind": "polygon",
             "points": [[0.0, 0.0], [0.06, 0.0],
                        [0.06, 1.0], [0.0, 1.0]],
             "attrs": {"label": "边缘排除区", "category": "exclude",
                       "exclude": True}},
        ],
        "thresholds": {
            "warn_n": 8, "warn_s": 2, "esc_n": 12, "esc_s": 2,
            "rec_n": 3, "rec_s": 2, "queue_warn_n": 6,
            "queue_warn_s": 5, "queue_esc_n": 10,
            "queue_esc_s": 5, "queue_rec_n": 3, "queue_rec_s": 3,
        },
        "samples": {
            "positive": ["多人持续聚集", "队伍人数持续超过门限"],
            "negative": ["零散路过", "排除区内人员"],
        },
    },
    "f02-fence-default": {
        "id": "f02-fence-default",
        "name": "F02 护栏翻越默认模板",
        "scenario": "F02",
        "description": "护栏两侧、护栏带、合法开口与遮挡区基础模板。",
        "requires_zone_calibration": True,
        "zones": [
            {"zone_id": "A侧", "kind": "polygon",
             "points": [[0.0, 0.2], [0.45, 0.2],
                        [0.45, 0.9], [0.0, 0.9]],
             "attrs": {"label": "A侧", "category": "side_a"}},
            {"zone_id": "护栏带", "kind": "band",
             "points": [[0.45, 0.2], [0.55, 0.2],
                        [0.55, 0.9], [0.45, 0.9]],
             "attrs": {"label": "护栏带", "category": "fence_band"}},
            {"zone_id": "B侧", "kind": "polygon",
             "points": [[0.55, 0.2], [1.0, 0.2],
                        [1.0, 0.9], [0.55, 0.9]],
             "attrs": {"label": "B侧", "category": "side_b"}},
            {"zone_id": "合法开口", "kind": "polygon",
             "points": [[0.42, 0.0], [0.58, 0.0],
                        [0.58, 0.16], [0.42, 0.16]],
             "attrs": {"label": "合法开口", "category": "opening",
                       "opening": True}},
            {"zone_id": "遮挡区", "kind": "polygon",
             "points": [[0.42, 0.62], [0.58, 0.62],
                        [0.58, 0.86], [0.42, 0.86]],
             "attrs": {"label": "遮挡区", "category": "occlusion"}},
        ],
        "thresholds": {
            "dedupe_window_s": 5, "occlusion_grace_s": 0.8,
            "band_timeout_s": 15,
        },
        "samples": {
            "positive": ["人员由一侧跨越护栏带到另一侧"],
            "negative": ["从合法开口通行", "仅沿护栏行走"],
        },
    },
    "f03-school-default": {
        "id": "f03-school-default",
        "name": "F03 校门护学默认模板",
        "scenario": "F03",
        "description": "候行、斑马线、车道、停止线和冲突区基础模板。",
        "requires_zone_calibration": True,
        "zones": [
            {"zone_id": "候行区", "kind": "polygon",
             "points": [[0.05, 0.58], [0.30, 0.58],
                        [0.30, 0.94], [0.05, 0.94]],
             "attrs": {"label": "候行区", "category": "waiting"}},
            {"zone_id": "斑马线", "kind": "polygon",
             "points": [[0.30, 0.42], [0.68, 0.42],
                        [0.68, 0.78], [0.30, 0.78]],
             "attrs": {"label": "斑马线", "category": "zebra"}},
            {"zone_id": "机动车道", "kind": "polygon",
             "points": [[0.28, 0.20], [0.96, 0.20],
                        [0.96, 0.82], [0.28, 0.82]],
             "attrs": {"label": "机动车道", "category": "vehicle_lane",
                       "lane_id": "lane-1"}},
            {"zone_id": "停止线", "kind": "line",
             "points": [[0.34, 0.72], [0.72, 0.72]],
             "attrs": {"label": "停止线", "category": "stop_line",
                       "lane_id": "lane-1", "direction": "left"}},
            {"zone_id": "冲突区", "kind": "polygon",
             "points": [[0.38, 0.44], [0.65, 0.44],
                        [0.65, 0.72], [0.38, 0.72]],
             "attrs": {"label": "冲突区", "category": "conflict",
                       "lane_id": "lane-1"}},
        ],
        "thresholds": {
            "req_n": 1, "req_s": 2, "esc_n": 5, "esc_s": 3,
            "yield_min_speed": 0.015, "queue_speed": 0.005,
            "jitter_threshold": 0.45, "min_confidence": 0.35,
        },
        "samples": {
            "positive": ["候行持续达到门限", "行人占用时车辆未停让"],
            "negative": ["行人远离冲突区", "车辆在停止线前停车"],
        },
    },
}


def list_templates() -> dict:
    items = []
    for template in _TEMPLATES.values():
        items.append({
            key: copy.deepcopy(template[key])
            for key in (
                "id", "name", "scenario", "description",
                "requires_zone_calibration", "samples")
        })
    return {"items": items}


def template_detail(template_id: str) -> dict:
    template = _TEMPLATES.get(str(template_id))
    if template is None:
        raise KeyError(f"template_not_found: {template_id}")
    return copy.deepcopy(template)


def apply_template(config_path: str, actor: str, template_id: str,
                   camera_id: str) -> dict:
    template = template_detail(template_id)
    if not config_path:
        raise ValueError("config_path_not_available")
    payload = get_draft(config_path) or get_current_payload(config_path)
    target = next((
        scenario for scenario in payload.get("scenarios", []) or []
        if str(scenario.get("scenario", "")) == template["scenario"]
        and str(scenario.get("camera_id", "")) == str(camera_id)
    ), None)
    if target is None:
        raise ValueError(
            f"scenario_not_found: {template['scenario']}@{camera_id}")
    target["zones"] = copy.deepcopy(template["zones"])
    params = target.setdefault("params", {})
    params.update(copy.deepcopy(template["thresholds"]))
    draft = save_draft(config_path, actor, payload)
    return {
        "template": template,
        "camera_id": str(camera_id),
        "draft": draft,
        "published": False,
        "requires_zone_calibration": True,
    }


def copy_scenario_config(config_path: str, actor: str, scenario: str,
                         source_camera_id: str, target_camera_id: str,
                         include_calendar: bool = False) -> dict:
    """Copy zones/params; an F03 calendar is opt-in and target-local."""
    if str(source_camera_id) == str(target_camera_id):
        raise ValueError("source_and_target_must_differ")
    payload = get_draft(config_path) or get_current_payload(config_path)
    rows = payload.get("scenarios", []) or []
    source = next((item for item in rows
                   if str(item.get("scenario", "")) == str(scenario)
                   and str(item.get("camera_id", ""))
                   == str(source_camera_id)), None)
    target = next((item for item in rows
                   if str(item.get("scenario", "")) == str(scenario)
                   and str(item.get("camera_id", ""))
                   == str(target_camera_id)), None)
    if source is None:
        raise ValueError(
            f"scenario_not_found: {scenario}@{source_camera_id}")
    if target is None:
        raise ValueError(
            f"scenario_not_found: {scenario}@{target_camera_id}")
    source_params = copy.deepcopy(source.get("params", {}) or {})
    target_calendar = copy.deepcopy(
        (target.get("params", {}) or {}).get("calendar"))
    if not include_calendar:
        source_params.pop("calendar", None)
        if target_calendar is not None:
            source_params["calendar"] = target_calendar
    target["zones"] = copy.deepcopy(source.get("zones", []) or [])
    target["params"] = source_params
    draft = save_draft(config_path, actor, payload)
    return {
        "scenario": str(scenario),
        "source_camera_id": str(source_camera_id),
        "target_camera_id": str(target_camera_id),
        "calendar_copied": bool(include_calendar),
        "draft": draft, "published": False,
        "requires_zone_calibration": True,
    }
