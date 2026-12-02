"""Zone override persistence and validation for the WebUI editor."""
from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

KNOWN_ZONE_KINDS = {"polygon", "rect", "line", "band"}
_LOCK = threading.Lock()


def zone_override_path(config_path: str) -> Path:
    return Path(config_path).with_suffix(".zones.json")


def normalize_zones(raw_zones) -> list[dict]:
    if not isinstance(raw_zones, list) or not raw_zones:
        raise ValueError("zones 必须是非空数组")
    if len(raw_zones) > 64:
        raise ValueError("zones 数量不能超过 64")

    normalized: list[dict] = []
    seen: set[str] = set()
    for i, raw in enumerate(raw_zones):
        if not isinstance(raw, dict):
            raise ValueError(f"zones[{i}] 必须是对象")
        zone_id = str(raw.get("zone_id", "")).strip()
        kind = str(raw.get("kind", "polygon")).strip()
        points = raw.get("points", [])
        attrs = raw.get("attrs", {})
        if not zone_id:
            raise ValueError(f"zones[{i}].zone_id 不能为空")
        if zone_id in seen:
            raise ValueError(f"zone_id 重复: {zone_id}")
        seen.add(zone_id)
        if kind not in KNOWN_ZONE_KINDS:
            raise ValueError(f"zones[{i}].kind 非法: {kind}")
        if not isinstance(points, list):
            raise ValueError(f"zones[{i}].points 必须是数组")
        minimum = 2 if kind == "line" else 4 if kind == "rect" else 3
        if len(points) < minimum:
            raise ValueError(f"zones[{i}] 至少需要 {minimum} 个点")
        clean_points = []
        for j, point in enumerate(points):
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError(f"zones[{i}].points[{j}] 必须是 [x,y]")
            x, y = point
            if (isinstance(x, bool) or isinstance(y, bool)
                    or not isinstance(x, (int, float))
                    or not isinstance(y, (int, float))
                    or not math.isfinite(float(x))
                    or not math.isfinite(float(y))
                    or not 0.0 <= float(x) <= 1.0
                    or not 0.0 <= float(y) <= 1.0):
                raise ValueError(
                    f"zones[{i}].points[{j}] 必须为 [0,1] 内数值")
            clean_points.append([round(float(x), 6), round(float(y), 6)])
        if not isinstance(attrs, dict):
            raise ValueError(f"zones[{i}].attrs 必须是对象")
        normalized.append({
            "zone_id": zone_id,
            "kind": kind,
            "points": clean_points,
            "attrs": dict(attrs),
        })
    return normalized


def load_zone_overrides(config_path: str) -> dict:
    path = zone_override_path(config_path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"区域覆盖文件非法: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"区域覆盖文件顶层必须是对象: {path}")
    return data


def apply_zone_overrides(raw: dict, overrides: dict) -> None:
    if not overrides:
        return
    if overrides.get("site_id") not in (None, raw.get("site_id")):
        raise ValueError(
            f"区域覆盖 site_id 不匹配: {overrides.get('site_id')} != "
            f"{raw.get('site_id')}")
    scenarios = overrides.get("scenarios", {})
    if not isinstance(scenarios, dict):
        raise ValueError("区域覆盖 scenarios 必须是对象")
    by_name = {
        str(item.get("scenario", "")): item
        for item in raw.get("scenarios", []) or []
    }
    for name, item in scenarios.items():
        if name not in by_name:
            continue
        if not isinstance(item, dict):
            raise ValueError(f"{name} 区域覆盖必须是对象")
        camera_id = str(item.get("camera_id", ""))
        if camera_id and camera_id != str(by_name[name].get("camera_id", "")):
            raise ValueError(f"{name} 区域覆盖 camera_id 不匹配")
        by_name[name]["zones"] = normalize_zones(item.get("zones"))


def save_zone_override(config_path: str, site_id: str, camera_id: str,
                       scenario: str, zones: list[dict]) -> Path:
    path = zone_override_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = normalize_zones(zones)
    with _LOCK:
        try:
            data = load_zone_overrides(config_path)
        except ValueError:
            data = {}
        data["site_id"] = site_id
        data["updated_at"] = datetime.now(
            timezone.utc).astimezone().isoformat(timespec="seconds")
        scenarios = data.setdefault("scenarios", {})
        scenarios[scenario] = {
            "camera_id": camera_id,
            "zones": clean,
        }
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        handle, tmp_name = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return path
