"""Create a small playback proxy for oversized local video files."""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from pathlib import Path

_LOCK = threading.Lock()
_VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".flv", ".wmv", ".m4v",
    ".ts", ".mpg", ".mpeg",
}


def _probe(uri: str) -> tuple[int, int, float]:
    output = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,avg_frame_rate",
        "-of", "csv=p=0", uri,
    ], timeout=20).decode("ascii", "ignore").strip()
    parts = output.split(",")
    width, height = int(parts[0]), int(parts[1])
    rate = parts[2] if len(parts) > 2 else "0/0"
    try:
        numerator, denominator = rate.split("/")
        fps = float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return width, height, fps


def playback_proxy_path(uri: str) -> Path:
    source = Path(uri)
    return source.with_name(f"{source.stem}.playback.mp4")


def prepare_playback_video(
        uri: str, *, fps: float = 10.0, max_side: int = 704,
        timeout_s: float = 240.0) -> tuple[str, dict]:
    """Return a bounded-resolution playback file, creating it when needed."""
    source = Path(uri)
    if (not source.is_file()
            or source.suffix.lower() not in _VIDEO_EXTENSIONS
            or source.stem.endswith(".playback")):
        return uri, {"proxy": False, "reason": "not_eligible"}

    try:
        width, height, source_fps = _probe(uri)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return uri, {
            "proxy": False,
            "reason": f"probe_failed: {type(exc).__name__}: {exc}",
        }
    if max(width, height) <= int(max_side):
        return uri, {
            "proxy": False,
            "reason": "already_small",
            "width": width,
            "height": height,
        }

    proxy = playback_proxy_path(uri)
    with _LOCK:
        try:
            if (proxy.is_file()
                    and proxy.stat().st_mtime_ns >= source.stat().st_mtime_ns):
                proxy_w, proxy_h, proxy_fps = _probe(str(proxy))
                return str(proxy), {
                    "proxy": True,
                    "cached": True,
                    "width": proxy_w,
                    "height": proxy_h,
                    "fps": proxy_fps,
                }

            scale = min(1.0, float(max_side) / max(width, height))
            target_w = max(2, int(round(width * scale)) // 2 * 2)
            target_h = max(2, int(round(height * scale)) // 2 * 2)
            target_fps = max(1.0, min(float(source_fps or fps or 10.0), 30.0))
            handle, temporary = tempfile.mkstemp(
                prefix=".playback-", suffix=".mp4", dir=str(source.parent))
            os.close(handle)
            prefix = ["nice", "-n", "10"] if os.name != "nt" else []
            command = prefix + [
                "ffmpeg", "-y", "-nostdin", "-v", "error",
                "-threads", "4", "-i", str(source),
                "-map", "0:v:0", "-an",
                "-vf", (
                    f"scale={target_w}:{target_h}:"
                    "force_original_aspect_ratio=decrease,"
                    f"pad={target_w}:{target_h}:(ow-iw)/2:"
                    "(oh-ih)/2:color=black"
                ),
                "-r", f"{target_fps:g}",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                "-g", "20", "-keyint_min", "20", "-sc_threshold", "0",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                temporary,
            ]
            try:
                subprocess.run(
                    command, check=True, timeout=timeout_s,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                os.replace(temporary, proxy)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            proxy_w, proxy_h, proxy_fps = _probe(str(proxy))
            return str(proxy), {
                "proxy": True,
                "cached": False,
                "width": proxy_w,
                "height": proxy_h,
                "fps": proxy_fps,
            }
        except Exception as exc:
            return uri, {
                "proxy": False,
                "reason": f"transcode_failed: {type(exc).__name__}: {exc}",
                "width": width,
                "height": height,
            }
