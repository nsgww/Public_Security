"""Atomic camera asset-register persistence."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

_LOCK = threading.Lock()
ASSET_FIELDS = {
    "installation_height", "orientation", "field_of_view", "occlusion",
    "permissions", "night_available", "vendor", "model", "serial_number",
    "maintenance",
}


def validate_asset(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("点位台账必须是对象")
    unknown = set(raw) - ASSET_FIELDS
    if unknown:
        raise ValueError(f"点位台账包含未知字段: {', '.join(sorted(unknown))}")
    result = dict(raw)
    if "installation_height" in result:
        height = float(result["installation_height"])
        if not 0 <= height <= 1000:
            raise ValueError("installation_height 必须在 0..1000 米")
        result["installation_height"] = height
    if "night_available" in result and not isinstance(
            result["night_available"], bool):
        raise ValueError("night_available 必须是布尔值")
    for key in ("orientation", "field_of_view", "occlusion", "permissions",
                "vendor", "model", "serial_number"):
        if key in result and not isinstance(result[key], (str, dict, list)):
            raise ValueError(f"{key} 类型非法")
    if "maintenance" in result and not isinstance(
            result["maintenance"], (dict, list, str)):
        raise ValueError("maintenance 类型非法")
    return result


class CameraRegistry:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"摄像机台账格式非法: {self.path}") from exc
        if not isinstance(data, dict):
            raise ValueError("摄像机台账顶层必须是对象")
        return {str(key): validate_asset(value) for key, value in data.items()}

    def get(self, camera_id: str) -> dict | None:
        item = self.load().get(str(camera_id))
        return dict(item) if item is not None else None

    def set(self, camera_id: str, asset: dict) -> None:
        camera_id = str(camera_id).strip()
        if not camera_id:
            raise ValueError("camera_id 不能为空")
        clean = validate_asset(asset)
        with _LOCK:
            data = self.load()
            data[camera_id] = clean
            self._write(data)

    def delete(self, camera_id: str) -> bool:
        with _LOCK:
            data = self.load()
            existed = str(camera_id) in data
            data.pop(str(camera_id), None)
            if existed:
                self._write(data)
            return existed

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp_name = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

