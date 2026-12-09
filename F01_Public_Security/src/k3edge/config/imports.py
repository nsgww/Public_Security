"""Safe, bounded configuration import previews and draft application."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path

import yaml

from .credentials import redact_uri, split_uri_credentials
from .loader import load_site
from .versions import get_current_payload, save_draft

MAX_PREVIEWS = 20
PREVIEW_TTL_SECONDS = 3600
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
_VALIDATION_SIDECAR_SUFFIXES = (
    ".credentials.json", ".zones.json", ".sources.json",
    ".thresholds.json", ".models.json", ".cameras.json",
)
_LOCK = threading.RLock()


def _canonical(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")


def _store_path(config_path: str | Path) -> Path:
    return Path(config_path).with_suffix(".import-previews.json")


def _atomic_json(path: Path, value: dict) -> None:
    handle, temporary = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _read_store(path: Path, now: float) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("import_preview_store_invalid") from exc
    entries = data.get("previews", {}) if isinstance(data, dict) else {}
    if not isinstance(entries, dict):
        raise ValueError("import_preview_store_invalid")
    live = {
        key: value for key, value in entries.items()
        if isinstance(value, dict)
        and float(value.get("expires_at", 0)) > now
    }
    return {"schema": 1, "previews": live}


def _validate_mapping(current: dict, imported: dict,
                      camera_mapping: dict | None) -> dict[str, str]:
    cameras = imported.get("cameras", []) or []
    if not isinstance(cameras, list) or any(
            not isinstance(item, dict) for item in cameras):
        raise ValueError("cameras_must_be_array")
    source_ids = [str(item.get("camera_id", "")) for item in cameras]
    if not all(source_ids) or len(set(source_ids)) != len(source_ids):
        raise ValueError("camera_id_missing_or_duplicate")
    mapping = ({str(key): str(value) for key, value in camera_mapping.items()}
               if camera_mapping is not None
               else {camera_id: camera_id for camera_id in source_ids})
    if set(mapping) != set(source_ids):
        raise ValueError("camera_mapping_must_cover_all_cameras")
    target_ids = {
        str(item.get("camera_id", ""))
        for item in current.get("cameras", []) or []
        if isinstance(item, dict)
    }
    if any(not value or value not in target_ids for value in mapping.values()):
        raise ValueError("camera_mapping_target_not_found")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("camera_mapping_duplicate_target")
    return mapping


def _candidate(current: dict, imported: dict,
               camera_mapping: dict | None) -> dict:
    if not isinstance(imported, dict):
        raise ValueError("payload_must_be_object")
    result = copy.deepcopy(imported)
    mapping = _validate_mapping(current, result, camera_mapping)
    current_cameras = {
        str(item.get("camera_id", "")): item
        for item in current.get("cameras", []) or []
        if isinstance(item, dict)
    }
    for camera in result.get("cameras", []) or []:
        target_id = mapping[str(camera.get("camera_id", ""))]
        camera["camera_id"] = target_id
        _sanitize_camera(camera, current_cameras.get(target_id, {}))
    for scenario in result.get("scenarios", []) or []:
        if not isinstance(scenario, dict):
            raise ValueError("scenarios_must_be_array")
        source_id = str(scenario.get("camera_id", ""))
        if source_id not in mapping:
            raise ValueError(f"scenario_camera_not_mapped: {source_id}")
        scenario["camera_id"] = mapping[source_id]
    result["site_id"] = current.get("site_id")
    return result


def _sanitize_camera(camera: dict, current: dict) -> None:
    """Redact imported URI userinfo and retain only existing references."""
    for key in (None, "inference_stream", "record_stream"):
        node = camera if key is None else camera.get(key)
        current_node = current if key is None else current.get(key)
        if not isinstance(node, dict):
            continue
        if node.get("uri") is not None:
            clean_uri, _credential = split_uri_credentials(str(node["uri"]))
            node["uri"] = redact_uri(clean_uri)
        if (not str(node.get("credential_ref", "")).strip()
                and isinstance(current_node, dict)):
            inherited = str(current_node.get("credential_ref", "")).strip()
            if inherited:
                node["credential_ref"] = inherited


def _redacted_payload(payload: dict) -> dict:
    result = copy.deepcopy(payload)
    for camera in result.get("cameras", []) or []:
        if isinstance(camera, dict):
            _sanitize_camera(camera, {})
    return result


def _validate_bindings(payload: dict) -> None:
    camera_ids = [
        str(item.get("camera_id", ""))
        for item in payload.get("cameras", []) or []
        if isinstance(item, dict)
    ]
    if not all(camera_ids) or len(camera_ids) != len(set(camera_ids)):
        raise ValueError("camera_id_missing_or_duplicate")
    seen_scenarios: set[str] = set()
    for scenario in payload.get("scenarios", []) or []:
        name = str(scenario.get("scenario", ""))
        camera_id = str(scenario.get("camera_id", ""))
        key = f"{name}@{camera_id}"
        if camera_id not in camera_ids:
            raise ValueError(f"scenario_camera_not_found: {key}")
        if key in seen_scenarios:
            raise ValueError(f"scenario_mapping_duplicate: {key}")
        seen_scenarios.add(key)
        zones = scenario.get("zones", []) or []
        zone_ids = [str(zone.get("zone_id", "")) for zone in zones
                    if isinstance(zone, dict)]
        if len(zone_ids) != len(zones) or not all(zone_ids):
            raise ValueError(f"zone_id_missing: {key}")
        if len(zone_ids) != len(set(zone_ids)):
            raise ValueError(f"zone_id_duplicate: {key}")
        categories: dict[str, set[str]] = {}
        for zone in zones:
            attrs = zone.get("attrs", {}) or {}
            category = str(attrs.get("category", zone.get("zone_id", "")))
            lane_id = str(attrs.get("lane_id", ""))
            categories.setdefault(category, set()).add(lane_id)
        required = {
            "F01": {"watch"},
            "F02": {"side_a", "fence_band", "side_b"},
            "F03": {"waiting", "zebra"},
        }.get(name, set())
        missing = required - set(categories)
        if missing:
            raise ValueError(
                f"zone_binding_missing: {key}: {','.join(sorted(missing))}")
        if name == "F03":
            lanes = {lane for lane in categories.get("vehicle_lane", set())
                     if lane}
            if not lanes:
                raise ValueError(f"lane_binding_missing: {key}")
            for category in ("stop_line", "conflict"):
                bound = {lane for lane in categories.get(category, set())
                         if lane}
                if bound != lanes:
                    raise ValueError(
                        f"lane_binding_missing: {key}: {category}")


def _validate_structure(config_path: str, payload: dict) -> None:
    encoded = yaml.safe_dump(
        payload, allow_unicode=True, sort_keys=False).encode("utf-8")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise ValueError("import_payload_too_large")
    handle, temporary = tempfile.mkstemp(
        prefix=Path(config_path).name + ".import.",
        suffix=".yaml", dir=str(Path(config_path).parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        load_site(temporary, apply_overrides=False)
    finally:
        temporary_path = Path(temporary)
        temporary_path.unlink(missing_ok=True)
        for suffix in _VALIDATION_SIDECAR_SUFFIXES:
            temporary_path.with_suffix(suffix).unlink(missing_ok=True)


def _index(payload: dict) -> tuple[dict, dict, dict]:
    cameras = {str(item.get("camera_id")): item
               for item in payload.get("cameras", []) or []}
    scenarios = {
        f"{item.get('scenario')}@{item.get('camera_id')}": item
        for item in payload.get("scenarios", []) or []}
    zones = {
        f"{scenario_key}/{zone.get('zone_id')}": zone
        for scenario_key, scenario in scenarios.items()
        for zone in scenario.get("zones", []) or []
    }
    return cameras, scenarios, zones


def _changes(before: dict, after: dict) -> list[dict]:
    rows = []
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        change = "added" if old is None else "removed" if new is None else "modified"
        rows.append({"key": key, "change": change,
                     "before": copy.deepcopy(old),
                     "after": copy.deepcopy(new)})
    return rows


def preview_import(config_path: str, payload: dict,
                   camera_mapping: dict | None = None) -> dict:
    """Validate an import and persist a bounded, hash-bound preview."""
    current = get_current_payload(config_path)
    candidate = _candidate(current, payload, camera_mapping)
    _validate_bindings(candidate)
    _validate_structure(config_path, candidate)
    digest = hashlib.sha256(_canonical(candidate)).hexdigest()
    before, after = _index(_redacted_payload(current)), _index(candidate)
    diff = {
        "cameras": _changes(before[0], after[0]),
        "scenarios": _changes(before[1], after[1]),
        "zones": _changes(before[2], after[2]),
    }
    now = time.time()
    entry = {
        "sha256": digest, "created_at": now,
        "expires_at": now + PREVIEW_TTL_SECONDS,
        "payload": candidate, "diff": diff,
    }
    path = _store_path(config_path)
    with _LOCK:
        store = _read_store(path, now)
        store["previews"][digest] = entry
        ordered = sorted(
            store["previews"].items(),
            key=lambda item: float(item[1].get("created_at", 0)),
            reverse=True)[:MAX_PREVIEWS]
        store["previews"] = dict(ordered)
        _atomic_json(path, store)
    return {"preview_id": digest, "sha256": digest, "diff": diff,
            "expires_at": entry["expires_at"]}


def apply_import(config_path: str, actor: str, preview_id: str) -> dict:
    """Write exactly the candidate bound to ``preview_id`` as a draft."""
    path = _store_path(config_path)
    now = time.time()
    with _LOCK:
        store = _read_store(path, now)
        entry = store["previews"].get(str(preview_id))
        if entry is None:
            raise ValueError("import_preview_not_found_or_expired")
        payload = entry.get("payload")
        digest = hashlib.sha256(_canonical(payload)).hexdigest()
        if digest != preview_id or digest != entry.get("sha256"):
            raise ValueError("import_preview_hash_mismatch")
        draft = save_draft(config_path, actor, copy.deepcopy(payload))
        del store["previews"][preview_id]
        _atomic_json(path, store)
    return {"preview_id": preview_id, "sha256": digest,
            "draft": draft, "published": False}


# Short aliases for callers that already namespace this module as ``imports``.
preview = preview_import
apply = apply_import
