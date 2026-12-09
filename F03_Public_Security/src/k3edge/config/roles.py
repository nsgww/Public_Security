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

# OpenStore 现网 role 名存在拼写差异（cv-detetion），按文档名做别名兼容。
ROLE_ALIASES = {
    "cv-counts": ("cv-counts", "cv-detetion", "cv-detection"),
    "cv-yolo": ("cv-yolo",),
    "cv-yolo-f02": ("cv-yolo-f02", "cv-yolo"),
    "cv-yolo-f03": ("cv-yolo-f03", "cv-yolo"),
    "cv-pose": ("cv-pose",),
    "cv-face": ("cv-face", "cv-privacy-face", "face"),
    "cv-plate": ("cv-plate", "cv-privacy-plate", "plate"),
}


def service_roles(site) -> list[str]:
    """按场景集合返回本服务关心的 OpenStore role。"""
    scenarios = {sc.scenario for sc in site.scenarios}
    roles: list[str] = []
    if "F01" in scenarios:
        roles.append("cv-counts")
    if "F02" in scenarios:
        roles.extend(("cv-yolo-f02", "cv-pose"))
    elif "F03" in scenarios:
        roles.append("cv-yolo-f03")
    elif "F04" in scenarios:
        roles.append("cv-yolo")
    if scenarios & {"F01", "F02", "F03"}:
        roles.append("cv-face")
    if scenarios & {"F02", "F03"}:
        roles.append("cv-plate")
    return roles


def detector_role(site) -> str:
    scenarios = {sc.scenario for sc in site.scenarios}
    if "F01" in scenarios:
        return "cv-counts"
    if "F02" in scenarios:
        return "cv-yolo-f02"
    if "F03" in scenarios:
        return "cv-yolo-f03"
    return "cv-yolo"


def load_current_roles() -> dict:
    try:
        data = json.loads(Path(ROLES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    roles = data.get("roles")
    return roles if isinstance(roles, dict) else {}


def role_runtime_path(role: str) -> str:
    roles = load_current_roles()
    for candidate in ROLE_ALIASES.get(role, (role,)):
        info = roles.get(candidate)
        path = ""
        if isinstance(info, dict):
            path = str(info.get("runtimePath", "") or "").strip()
        if not path:
            current = Path(RUNTIME_ROOT) / candidate / "current"
            if current.exists():
                path = str(current)
        if path:
            return path
    return ""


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
