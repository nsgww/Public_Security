"""Smoke 17: RTSP low-latency command and live frame handoff."""
import io
import queue
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.ingestion.rtsp import RtspSource  # noqa: E402


def main() -> None:
    src = RtspSource(
        "cam-test", "rtsp://example.invalid/live",
        width=64, height=36, fps=10)
    cmd = src.ffmpeg_command()
    text = " ".join(cmd)
    for option in (
            "nobuffer+discardcorrupt", "-flags low_delay", "-probesize 32768",
            "-analyzeduration 0", "-max_delay 0", "-reorder_queue_size 0",
            "-fps_mode passthrough", "fps=10"):
        assert option in text, option

    frame = bytes(64 * 36 * 3)
    seen = []

    class Proc:
        stdout = io.BytesIO(frame)

    src.set_frame_sink(
        lambda data, width, height: seen.append((data, width, height)))
    src._reader_loop(Proc(), queue.Queue(maxsize=1))
    assert len(seen) == 1
    assert seen[0][0] == frame
    assert seen[0][1:] == (64, 36)

    class ShortRead:
        """FileIO without buffering may legally return fewer bytes than asked."""

        def __init__(self, payload: bytes, chunk_size: int):
            self._payload = memoryview(payload)
            self._chunk_size = chunk_size

        def read(self, size: int) -> bytes:
            take = min(size, self._chunk_size, len(self._payload))
            if take <= 0:
                return b""
            chunk = bytes(self._payload[:take])
            self._payload = self._payload[take:]
            return chunk

    seen.clear()

    class PartialProc:
        stdout = ShortRead(frame, 97)

    src._reader_loop(PartialProc(), queue.Queue(maxsize=1))
    assert len(seen) == 1
    assert seen[0][0] == frame
    assert seen[0][1:] == (64, 36)
    print("rtsp low latency ok")


if __name__ == "__main__":
    main()
