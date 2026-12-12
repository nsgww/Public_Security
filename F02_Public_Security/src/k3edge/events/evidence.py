"""事件证据：帧快照落盘 + SHA-256 校验。

M0 用二进制 PPM（P6）保存原图，零依赖、可校验；
M1 起由录像模块补充事件短片（ffmpeg 截段），契约不变：evidence_ref + sha256。
"""
from __future__ import annotations

import hashlib
import binascii
import os
import struct
import tempfile
import zlib


def save_snapshot(image, evidence_dir: str, event_id: str, tag: str = "snap") -> tuple[str, str]:
    """保存帧快照，返回 (文件路径, sha256)。image 为 HxWx3 uint8 或 None。"""
    if image is None:
        return "", ""
    os.makedirs(evidence_dir, exist_ok=True)
    path = os.path.join(evidence_dir, f"{event_id}.{tag}.ppm")
    h, w = image.shape[0], image.shape[1]
    header = f"P6\n{w} {h}\n255\n".encode("ascii")
    handle, temp_path = tempfile.mkstemp(
        prefix=f".{event_id}.{tag}.", suffix=".tmp", dir=evidence_dir)
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(header)
            f.write(image.tobytes())
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    return path, digest


def cleanup_partial_snapshots(evidence_dir: str) -> int:
    removed = 0
    if not os.path.isdir(evidence_dir):
        return removed
    for name in os.listdir(evidence_dir):
        if not (name.startswith(".") and name.endswith(".tmp")):
            continue
        try:
            os.unlink(os.path.join(evidence_dir, name))
            removed += 1
        except OSError:
            pass
    return removed


def ppm_to_png(data: bytes, max_pixels: int = 20_000_000) -> bytes:
    """Convert our binary P6 snapshots to PNG using only the standard library."""
    if not isinstance(data, bytes):
        raise ValueError("snapshot must be bytes")

    def token(offset: int) -> tuple[bytes, int]:
        while offset < len(data):
            if data[offset] in b" \t\r\n":
                offset += 1
            elif data[offset] == ord("#"):
                newline = data.find(b"\n", offset)
                if newline < 0:
                    raise ValueError("invalid PPM comment")
                offset = newline + 1
            else:
                break
        start = offset
        while offset < len(data) and data[offset] not in b" \t\r\n#":
            offset += 1
        if start == offset:
            raise ValueError("invalid PPM header")
        return data[start:offset], offset

    magic, offset = token(0)
    width_raw, offset = token(offset)
    height_raw, offset = token(offset)
    maxval_raw, offset = token(offset)
    try:
        width, height, maxval = (
            int(width_raw), int(height_raw), int(maxval_raw))
    except ValueError as exc:
        raise ValueError("invalid PPM dimensions") from exc
    if magic != b"P6" or width <= 0 or height <= 0 or maxval != 255:
        raise ValueError("unsupported PPM format")
    if width * height > max_pixels:
        raise ValueError("snapshot dimensions exceed limit")
    if offset >= len(data) or data[offset] not in b" \t\r\n":
        raise ValueError("invalid PPM raster separator")
    if data[offset:offset + 2] == b"\r\n":
        offset += 2
    else:
        offset += 1
    row_bytes = width * 3
    pixels = data[offset:]
    if len(pixels) != row_bytes * height:
        raise ValueError("PPM raster length mismatch")
    scanlines = b"".join(
        b"\x00" + pixels[row * row_bytes:(row + 1) * row_bytes]
        for row in range(height)
    )

    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return (struct.pack(">I", len(payload)) + body
                + struct.pack(">I", binascii.crc32(body) & 0xffffffff))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(scanlines))
            + chunk(b"IEND", b""))
