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

from .credentials import migrate_legacy_source, redact_uri

_LOCK = threading.Lock()
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".flv", ".wmv", ".m4v",
                    ".ts", ".mpg", ".mpeg"}
MAX_VIDEO_BYTES = 513 * 1024 * 1024


def source_override_path(config_path: str) -> Path:
    return Path(config_path).with_suffix(".sources.json")


def normalize_rtsp_source(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("source 必须是对象")
    uri = redact_uri((str(raw.get("uri", ""))
           .replace("\\", "")
           .replace('"', "")
           .strip()))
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


def _normalize_stream(raw: dict, fallback: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("stream 必须是对象")
    merged = dict(fallback)
    merged.update(raw)
    clean = normalize_rtsp_source(merged)
    if merged.get("credential_ref"):
        clean["credential_ref"] = str(merged["credential_ref"])
    return clean


def video_upload_dir() -> Path:
    root = Path(__file__).resolve().parents[4] / "data" / "uploads" / "videos"
    if root.name == "videos" and not root.exists():
        project_root = root
        for _ in range(4):
            project_root = project_root.parent
        if project_root.name != "Public_Security":
            project_root = Path.cwd()
        root = project_root / "data" / "uploads" / "videos"
    return root


def safe_video_path(filename: str) -> Path:
    raw_name = Path(filename or "").name.strip()
    stem = Path(raw_name).stem
    suffix = Path(raw_name).suffix.lower()
    if not stem or len(stem) > 96 or suffix not in VIDEO_EXTENSIONS:
        raise ValueError("文件名必须是常见视频格式且不超过 96 字符")
    safe_stem = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "_", stem).strip("_")
    if not safe_stem:
        safe_stem = "video"
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    return video_upload_dir() / f"{timestamp}_{safe_stem}{suffix}"


def normalize_file_source(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("source 必须是对象")
    uri = str(raw.get("uri", "")).strip()
    if not uri or not (Path(uri).is_absolute()
                       or uri.startswith("/")) or Path(uri).is_dir():
        raise ValueError("uri 必须是板端离线视频的绝对文件路径")
    if Path(uri).suffix.lower() not in VIDEO_EXTENSIONS:
        allowed = ", ".join(sorted(VIDEO_EXTENSIONS))
        raise ValueError(f"仅支持离线视频格式: {allowed}")
    width = int(raw.get("width", 0))
    height = int(raw.get("height", 0))
    fps = int(raw.get("fps", 4))
    if not 0 <= width <= 4096 or not 0 <= height <= 4096:
        raise ValueError("width/height 必须在 0..4096，0 表示保持原分辨率")
    if (width == 0) != (height == 0):
        raise ValueError("width/height 必须同时为 0 或同时大于 0")
    if not 1 <= fps <= 30:
        raise ValueError("fps 必须在 1..30")
    return {
        "source": "file", "uri": uri,
        "width": width, "height": height, "fps": fps,
    }


def normalize_disconnected_source(raw: dict) -> dict:
    width = int(raw.get("width", 704))
    height = int(raw.get("height", 576))
    fps = int(raw.get("fps", 10))
    if not 1 <= width <= 4096 or not 1 <= height <= 4096:
        raise ValueError("width/height 必须在 1..4096")
    if not 1 <= fps <= 30:
        raise ValueError("fps 必须在 1..30")
    return {
        "source": "none",
        "uri": "",
        "width": width,
        "height": height,
        "fps": fps,
    }


def normalize_source(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("source 必须是对象")
    source_type = str(raw.get("source", "rtsp")).strip().lower()
    if source_type in ("none", "disconnected"):
        return normalize_disconnected_source(raw)
    if source_type == "rtsp":
        if "inference_stream" not in raw and "record_stream" not in raw:
            clean = normalize_rtsp_source(raw)
        else:
            fallback = {
                "uri": raw.get("uri", ""), "width": raw.get("width", 704),
                "height": raw.get("height", 576), "fps": raw.get("fps", 10),
            }
            inference = _normalize_stream(
                raw.get("inference_stream") or fallback, fallback)
            record = _normalize_stream(
                raw.get("record_stream") or inference, inference)
            clean = {
                "source": "rtsp", "uri": inference["uri"],
                "width": inference["width"], "height": inference["height"],
                "fps": inference["fps"],
                "inference_stream": {
                    key: inference[key] for key in
                    ("uri", "width", "height", "fps", "credential_ref")
                    if key in inference
                },
                "record_stream": {
                    key: record[key] for key in
                    ("uri", "width", "height", "fps", "credential_ref")
                    if key in record
                },
            }
        for key in ("device_id", "credential_ref"):
            if raw.get(key):
                clean[key] = str(raw[key])
        if "asset" in raw:
            if not isinstance(raw["asset"], dict):
                raise ValueError("asset 必须是对象")
            clean["asset"] = dict(raw["asset"])
        return clean
    if source_type == "file":
        return normalize_file_source(raw)
    raise ValueError(f"非法视频源类型: {source_type}")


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
    sources = data.get("sources", {})
    if not isinstance(sources, dict):
        raise ValueError("视频源覆盖 sources 必须是对象")
    migrated = False
    for camera_id, raw_source in sources.items():
        if isinstance(raw_source, dict):
            migrated = (
                migrate_legacy_source(config_path, str(camera_id), raw_source)
                or migrated)
    if migrated:
        _write_source_overrides(path, data)
    return data


def _write_source_overrides(path: Path, data: dict) -> None:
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
        clean = normalize_source(raw_source)
        by_id[camera_id].update(clean)


def save_source_override(config_path: str, site_id: str, camera_id: str,
                         raw_source: dict, scenario: str = "") -> Path:
    path = source_override_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = normalize_source(raw_source)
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
        _write_source_overrides(path, data)
    return path
