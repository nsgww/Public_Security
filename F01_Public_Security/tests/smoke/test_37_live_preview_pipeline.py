"""Smoke 37: offline decode keeps producing live preview independently."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.ingestion.file_replay import FileReplaySource  # noqa: E402


def main() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        print("live preview pipeline skipped (ffmpeg not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="k3t37_"))
    video = tmp / "live-source.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "testsrc=size=320x180:rate=15", "-t", "2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], check=True)

    source = FileReplaySource(
        "cam-live", str(video), width=160, height=90, fps=10, loop=False)
    arrivals: list[float] = []
    source.set_frame_sink(
        lambda data, width, height: arrivals.append(time.monotonic()))
    try:
        source.open()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and len(arrivals) < 5:
            time.sleep(0.05)
        assert len(arrivals) >= 5, len(arrivals)
        before = len(arrivals)
        time.sleep(0.5)
        assert len(arrivals) > before, (before, len(arrivals))

        # The analysis consumer reads only the latest decoded frame, so its
        # first frame is already ahead of the slow consumer's frame index.
        frame = source.read()
        assert frame is not None
        assert frame.image.shape == (90, 160, 3)
        assert frame.seq > 0
    finally:
        source.close()
    print("live preview pipeline ok")


if __name__ == "__main__":
    main()
