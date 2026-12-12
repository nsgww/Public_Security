"""SpaceMIT VPU hardware decode selection with safe software fallback."""
from __future__ import annotations

import os
from pathlib import Path
import select
import subprocess
import tempfile
import threading

_LOCK = threading.Lock()
_CODECS: dict[tuple[str, int, int], str] = {}
_AVAILABLE: bool | None = None
_CLEANED_STALE = False


def _cleanup_stale_fifos() -> None:
    global _CLEANED_STALE
    if _CLEANED_STALE or os.name != "posix":
        return
    _CLEANED_STALE = True
    tmp = Path(tempfile.gettempdir())
    for path in tmp.glob("k3_frames_*_*"):
        try:
            pid = int(path.name.split("_")[2])
        except (IndexError, ValueError):
            continue
        if pid == os.getpid() or Path(f"/proc/{pid}").exists():
            continue
        try:
            path.unlink()
        except OSError:
            pass


def hw_decode_enabled() -> bool:
    return os.environ.get("K3_HW_DECODE", "1").lower() not in (
        "0", "false", "no", "off")


def stcodec_available() -> bool:
    global _AVAILABLE
    if not hw_decode_enabled() or os.name == "nt":
        return False
    if _AVAILABLE is not None:
        return _AVAILABLE
    ok = (
        Path("/dev/udma").exists()
        and os.access("/dev/udma", os.R_OK | os.W_OK)
        and any(
            node.exists() and os.access(node, os.R_OK | os.W_OK)
            for node in Path("/dev").glob("video*")
            if node.is_char_device()
        )
    )
    _AVAILABLE = bool(ok)
    return _AVAILABLE


def probe_codec(uri: str) -> str:
    path = Path(uri)
    if not path.is_file():
        return ""
    try:
        stat = path.stat()
        key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return ""
    with _LOCK:
        if key in _CODECS:
            return _CODECS[key]
    try:
        codec = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name", "-of", "csv=p=0", uri,
        ], timeout=10).decode("ascii", "ignore").strip().lower()
    except (OSError, subprocess.SubprocessError):
        return ""
    with _LOCK:
        if len(_CODECS) < 128:
            _CODECS[key] = codec
    return codec


def supports_file_hw_decode(uri: str) -> bool:
    return stcodec_available() and probe_codec(uri) == "h264"


def decoder_input_args(uri: str, *, software_threads: int = 2,
                       allow_rtsp_probe: bool = False) -> tuple[list[str], bool]:
    """Return (ffmpeg input args, used_hardware)."""
    if not stcodec_available():
        return ["-threads", str(software_threads)], False
    if uri.lower().startswith(("rtsp://", "rtsps://")):
        if os.environ.get("K3_RTSP_HW_DECODE", "1").lower() not in (
                "0", "false", "no", "off"):
            return ["-c:v", "h264_stcodec", "-threads", "1"], True
        return ["-threads", "1"], False
    if probe_codec(uri) == "h264":
        return ["-c:v", "h264_stcodec", "-threads", "1"], True
    return ["-threads", str(software_threads)], False


class RawFrameOutput:
    """Keep rawvideo frames separate from SpaceMIT MPP stdout debug logs.

    The vendor h264_stcodec plugin writes unconditional [MPP-DEBUG] lines to
    stdout. When raw frames also use stdout, those bytes shift RGB alignment
    and distort colors. With hardware decode enabled, ffmpeg writes frames to
    a private FIFO while MPP's stdout goes to /dev/null.
    """

    def __init__(self, hardware_decode: bool):
        self.enabled = bool(hardware_decode and os.name == "posix")
        self.fifo_path: str | None = None
        self.fd: int | None = None

    def output_args(self) -> list[str]:
        if not self.enabled:
            return ["-"]
        with _LOCK:
            _cleanup_stale_fifos()
        self.fifo_path = tempfile.mktemp(prefix=f"k3_frames_{os.getpid()}_")
        os.mkfifo(self.fifo_path, 0o600)
        self.fd = os.open(self.fifo_path, os.O_RDWR | os.O_NONBLOCK)
        return ["-y", self.fifo_path]

    def popen_stdout(self):
        return subprocess.PIPE if not self.enabled else subprocess.DEVNULL

    def read_exact(self, size: int, stop_event: threading.Event,
                   fallback_read) -> bytes:
        buf = bytearray()
        fd = self.fd
        while len(buf) < size and not stop_event.is_set():
            if not self.enabled:
                chunk = fallback_read(size - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
                continue
            if fd is None:
                break
            ready, _, _ = select.select([fd], [], [], 0.25)
            if not ready:
                continue
            try:
                chunk = os.read(fd, size - len(buf))
            except BlockingIOError:
                continue
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        if self.fifo_path is not None:
            try:
                os.unlink(self.fifo_path)
            except OSError:
                pass
            self.fifo_path = None
