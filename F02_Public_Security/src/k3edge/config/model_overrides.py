"""Persist detector model selection without rewriting the main YAML."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.Lock()


def model_override_path(config_path: str) -> Path:
    return Path(config_path).with_suffix(".models.json")


def normalize_detector(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("detector 必须是对象")
    backend = str(raw.get("backend", "onnx")).strip().lower()
    if backend not in ("onnx", "auto"):
        raise ValueError("模型切换只支持 onnx/auto 后端")
    path = str(raw.get("path", "")).strip()
    if not path or not Path(path).is_absolute():
        raise ValueError("模型 path 必须是绝对路径")
    if Path(path).suffix.lower() != ".onnx":
        raise ValueError("模型文件必须是 .onnx")
    input_size = int(raw.get("input_size", 640))
    threads = int(raw.get("threads", 8))
    conf = float(raw.get("conf", 0.25))
    iou = float(raw.get("iou", 0.45))
    if not 32 <= input_size <= 4096:
        raise ValueError("input_size 必须在 32..4096")
    if not 1 <= threads <= 64:
        raise ValueError("threads 必须在 1..64")
    if not 0.0 <= conf <= 1.0:
        raise ValueError("conf 必须在 0..1")
    if not 0.0 <= iou <= 1.0:
        raise ValueError("iou 必须在 0..1")
    return {
        "backend": backend,
        "path": path,
        "input_size": input_size,
        "threads": threads,
        "conf": conf,
        "iou": iou,
    }


def load_model_overrides(config_path: str) -> dict:
    path = model_override_path(config_path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"模型覆盖文件非法: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"模型覆盖文件顶层必须是对象: {path}")
    return data


def apply_model_overrides(raw: dict, overrides: dict) -> None:
    if not overrides:
        return
    if overrides.get("site_id") not in (None, raw.get("site_id")):
        raise ValueError(
            f"模型覆盖 site_id 不匹配: {overrides.get('site_id')} != "
            f"{raw.get('site_id')}")
    detector = overrides.get("detector")
    models = raw.setdefault("models", {})
    if not isinstance(models, dict):
        raise ValueError("models 必须是对象")
    if detector is not None:
        clean = normalize_detector(detector)
        current = models.setdefault("detector", {})
        if not isinstance(current, dict):
            raise ValueError("models.detector 必须是对象")
        current.update(clean)
    pose = overrides.get("pose")
    if pose is not None:
        clean_pose = normalize_pose(pose)
        current_pose = models.setdefault("pose", {})
        if not isinstance(current_pose, dict):
            raise ValueError("models.pose 必须是对象")
        current_pose.update(clean_pose)


def save_model_override(config_path: str, site_id: str, detector: dict) -> Path:
    path = model_override_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = normalize_detector(detector)
    with _LOCK:
        try:
            data = load_model_overrides(config_path)
        except ValueError:
            data = {}
        data["site_id"] = site_id
        data["updated_at"] = datetime.now(
            timezone.utc).astimezone().isoformat(timespec="seconds")
        data["detector"] = clean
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


def normalize_pose(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("pose 必须是对象")
    backend = str(raw.get("backend", "onnxruntime")).strip().lower()
    if backend not in ("onnxruntime", "onnx", "auto"):
        raise ValueError("姿势模型切换只支持 onnxruntime/onnx/auto 后端")
    path = str(raw.get("path", "")).strip()
    if not path or not Path(path).is_absolute():
        raise ValueError("姿势模型 path 必须是绝对路径")
    if Path(path).suffix.lower() != ".onnx":
        raise ValueError("姿势模型文件必须是 .onnx")
    input_size = int(raw.get("input_size", 640))
    conf = float(raw.get("conf", 0.5))
    if not 32 <= input_size <= 4096:
        raise ValueError("input_size 必须在 32..4096")
    if not 0.0 <= conf <= 1.0:
        raise ValueError("conf 必须在 0..1")
    return {
        "backend": backend,
        "path": path,
        "input_size": input_size,
        "conf": conf,
    }


def save_pose_override(config_path: str, site_id: str, pose: dict) -> Path:
    path = model_override_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = normalize_pose(pose)
    with _LOCK:
        try:
            data = load_model_overrides(config_path)
        except ValueError:
            data = {}
        data["site_id"] = site_id
        data["updated_at"] = datetime.now(
            timezone.utc).astimezone().isoformat(timespec="seconds")
        data["pose"] = clean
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
