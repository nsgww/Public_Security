"""Smoke 35: offline file remains previewable when inference fails."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import CameraCfg, ScenarioCfg, SiteCfg, ZoneCfg  # noqa: E402
from k3edge.perception.detector import Detector  # noqa: E402


class FailingDetector(Detector):
    def __init__(self):
        self.model_version = "failing-test-model"

    def detect(self, image):
        raise ValueError("unsupported_test_output")


def main() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        print("offline preview skipped (ffmpeg not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="k3t35_"))
    video = tmp / "clip.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "testsrc=size=320x180:rate=8", "-t", "1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], check=True)

    site = SiteCfg(
        site_id="offline-preview",
        config_version="test-v1",
        cameras=[CameraCfg(
            "cam-file", "file", str(video), width=160, height=90, fps=4)],
        scenarios=[ScenarioCfg(
            "F01", "cam-file", "test-v1",
            zones=[ZoneCfg(
                "区域", "polygon",
                [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
                {"category": "watch"})],
            params={"warn_n": 99})],
    )
    app = EdgeApp(site, data_dir=str(tmp / "data"), loop=True,
                  detector=FailingDetector())
    try:
        stats = app.run(max_frames=3, speed=0)
        assert stats["rounds"] == 3, stats
        time.sleep(0.4)
        assert app.preview.get("cam-file") is not None
        health = app.health_snapshot()
        source = health["sources"][0]
        assert "unsupported_test_output" in source["inference_error"], source
    finally:
        app.close()
    print("offline preview resilience ok")


if __name__ == "__main__":
    main()
