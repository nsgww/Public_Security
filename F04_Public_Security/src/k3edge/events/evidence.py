"""事件证据：帧快照落盘 + SHA-256 校验。

M0 用二进制 PPM（P6）保存原图，零依赖、可校验；
M1 起由录像模块补充事件短片（ffmpeg 截段），契约不变：evidence_ref + sha256。
"""
from __future__ import annotations

import hashlib
import os


def save_snapshot(image, evidence_dir: str, event_id: str, tag: str = "snap") -> tuple[str, str]:
    """保存帧快照，返回 (文件路径, sha256)。image 为 HxWx3 uint8 或 None。"""
    if image is None:
        return "", ""
    os.makedirs(evidence_dir, exist_ok=True)
    path = os.path.join(evidence_dir, f"{event_id}.{tag}.ppm")
    h, w = image.shape[0], image.shape[1]
    header = f"P6\n{w} {h}\n255\n".encode("ascii")
    with open(path, "wb") as f:
        f.write(header)
        f.write(image.tobytes())
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    return path, digest
