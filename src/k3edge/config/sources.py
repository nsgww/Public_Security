"""Per-scene RTSP source override persistence."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
import re
from urllib.parse import urlparse

_LOCK = threading.Lock()


def source_override_path(config_path: str) -> Path:
    return Path(config_path).with_suffix(".sources.json")


def normalize_rtsp_source(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("source 必须是对象")
    uri = (str(raw.get("uri", ""))
           .replace("\\", "")
           .replace('"', "")
           .strip())
    schemes = list(re.finditer(r"rtsp[s]?://", uri, flags=re.IGNORECASE))
    if len(schemes) > 1:
        uri = uri[:schemes[1].start()].rstrip("/")
    if not uri.lower().startswith(("rtsp://", "rtsps://")):
        raise ValueError("uri 必须是有效的 rtsp:// 或 rtsps:// 地址")
    parsed = urlparse(uri)
    if parsed.scheme not in ("rtsp", "rtsps") or not parsed.hostname:
        raise ValueError("uri 必须是有效的 rtsp:// 或 rtsps:// 地址")
    width = int(raw.get("width", 704))
    height = int(raw.get("height", 576))
    fps = int(raw.get("fps", 10))
    if not 1 <= width <= 4096 or not 1 <= height <= 4096:
        raise ValueError("width/height 必须在 1..4096")
    if not 1 <= fps <= 30:
        raise ValueError("fps 必须在 1..30")
    return {
        "source": "rtsp", "uri": uri,
        "width": width, "height": height, "fps": fps,
    }


def load_source_overrides(config_path: str) -> dict:
    path = source_override_path(config_path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"视频源覆盖文件非法: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"视频源覆盖文件顶层必须是对象: {path}")
    return data


def apply_source_overrides(raw: dict, overrides: dict) -> None:
    if not overrides:
        return
    if overrides.get("site_id") not in (None, raw.get("site_id")):
        raise ValueError(
            f"视频源覆盖 site_id 不匹配: {overrides.get('site_id')} != "
            f"{raw.get('site_id')}")
    sources = overrides.get("sources", {})
    if not isinstance(sources, dict):
        raise ValueError("视频源覆盖 sources 必须是对象")
    by_id = {
        str(camera.get("camera_id", "")): camera
        for camera in raw.get("cameras", []) or []
    }
    for camera_id, raw_source in sources.items():
        if camera_id not in by_id:
            continue
        clean = normalize_rtsp_source(raw_source)
        by_id[camera_id].update(clean)


def save_source_override(config_path: str, site_id: str, camera_id: str,
                         raw_source: dict, scenario: str = "") -> Path:
    path = source_override_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = normalize_rtsp_source(raw_source)
    if scenario:
        clean["scenario"] = scenario
    with _LOCK:
        try:
            data = load_source_overrides(config_path)
        except ValueError:
            data = {}
        data["site_id"] = site_id
        data["updated_at"] = datetime.now(
            timezone.utc).astimezone().isoformat(timespec="seconds")
        sources = data.setdefault("sources", {})
        sources[camera_id] = clean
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
