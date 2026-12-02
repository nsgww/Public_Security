"""Persistence for editable F01 person-count threshold overrides."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.Lock()


def threshold_override_path(config_path: str) -> Path:
    return Path(config_path).with_suffix(".thresholds.json")


def load_threshold_overrides(config_path: str) -> dict:
    path = threshold_override_path(config_path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"人数阈值覆盖文件非法: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"人数阈值覆盖文件顶层必须是对象: {path}")
    return data


def apply_threshold_overrides(raw: dict, overrides: dict) -> None:
    if not overrides:
        return
    if overrides.get("site_id") not in (None, raw.get("site_id")):
        raise ValueError("人数阈值覆盖 site_id 不匹配")
    scenarios = overrides.get("scenarios", {})
    if not isinstance(scenarios, dict):
        raise ValueError("人数阈值覆盖 scenarios 必须是对象")
    by_name = {
        (str(item.get("scenario", "")), str(item.get("camera_id", ""))): item
        for item in raw.get("scenarios", []) or []
    }
    for key, item in scenarios.items():
        if not isinstance(item, dict):
            raise ValueError(f"{key} 人数阈值覆盖必须是对象")
        scenario = str(item.get("scenario", ""))
        camera_id = str(item.get("camera_id", ""))
        target = by_name.get((scenario, camera_id))
        if target is None:
            continue
        params = item.get("params", {})
        if not isinstance(params, dict):
            raise ValueError(f"{key} params 必须是对象")
        target.setdefault("params", {}).update(params)


def save_threshold_override(config_path: str, site_id: str, camera_id: str,
                            scenario: str, params: dict) -> Path:
    path = threshold_override_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        try:
            data = load_threshold_overrides(config_path)
        except ValueError:
            data = {}
        data["site_id"] = site_id
        data["updated_at"] = datetime.now(
            timezone.utc).astimezone().isoformat(timespec="seconds")
        scenarios = data.setdefault("scenarios", {})
        key = f"{scenario}:{camera_id}"
        previous = scenarios.get(key, {})
        merged = dict(previous.get("params", {})) if isinstance(previous, dict) else {}
        merged.update(params)
        scenarios[key] = {
            "scenario": scenario,
            "camera_id": camera_id,
            "params": merged,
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
