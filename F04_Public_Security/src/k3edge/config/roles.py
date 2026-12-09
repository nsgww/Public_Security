"""OpenStore current-roles.json 模型源解析。

边界：只读 /app/lg-store/database/models/current-roles.json（或 runtime/<role>/current 软链），
并把 runtimePath 解析为可加载的模型文件。下载、解压、写 current-roles.json 属 OpenStore。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROLES_FILE = os.environ.get(
    "K3_ROLES_FILE",
    "/app/lg-store/database/models/current-roles.json")
RUNTIME_ROOT = os.environ.get(
    "K3_RUNTIME_ROOT",
    "/app/lg-store/database/models/runtime")


def service_roles(site) -> list[str]:
    """按场景集合返回本服务关心的 OpenStore role。"""
    scenarios = {sc.scenario for sc in site.scenarios}
    roles: list[str] = []
    if "F01" in scenarios:
        roles.append("cv-counts")
    if scenarios & {"F02", "F03", "F04"}:
        roles.append("cv-yolo")
    if "F02" in scenarios:
        roles.append("cv-pose")
    return roles


def detector_role(site) -> str:
    return "cv-counts" if "F01" in {sc.scenario for sc in site.scenarios} \
        else "cv-yolo"


def load_current_roles() -> dict:
    try:
        data = json.loads(Path(ROLES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    roles = data.get("roles")
    return roles if isinstance(roles, dict) else {}


def role_runtime_path(role: str) -> str:
    info = load_current_roles().get(role)
    path = ""
    if isinstance(info, dict):
        path = str(info.get("runtimePath", "") or "").strip()
    if not path:
        current = Path(RUNTIME_ROOT) / role / "current"
        if current.exists():
            path = str(current)
    return path


def resolve_model_file(runtime_path: str) -> str:
    """runtimePath 可能是模型文件，也可能是模型包解压目录。"""
    if not runtime_path:
        return ""
    path = Path(runtime_path)
    if path.is_file():
        return str(path)
    if not path.is_dir():
        return ""
    try:
        candidates = sorted(path.rglob("*.onnx"))
    except OSError:
        return ""
    if not candidates:
        return ""
    for candidate in candidates:
        if candidate.name == "end2end.onnx":
            return str(candidate)
    return str(candidates[0])


def role_model_file(role: str) -> str:
    return resolve_model_file(role_runtime_path(role))
