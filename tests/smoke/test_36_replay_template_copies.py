#!/usr/bin/env python3
"""Verify F01/F02 standalone copies expose valid templates and replay jobs."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CASES = {
    "F01_Public_Security": (
        "f01-gathering-default", "cam-f01", "F01"),
    "F02_Public_Security": (
        "f02-fence-default", "cam-f02", "F02"),
}


def child(project: str) -> None:
    template_id, camera_id, scenario = CASES[project]
    sys.path.insert(0, str(ROOT / project / "src"))
    from k3edge.app import EdgeApp
    from k3edge.config.loader import load_site
    from k3edge.config.templates import apply_template, list_templates
    from k3edge.ingestion.disconnected import DisconnectedSource
    from k3edge.replay import ReplayJobs

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config_path = root / "site.yaml"
        shutil.copyfile(ROOT / project / "config/site.yaml", config_path)
        applied = apply_template(
            str(config_path), "config", template_id, camera_id)
        assert applied["published"] is False
        assert applied["requires_zone_calibration"] is True
        assert len(list_templates()["items"]) == 3
        load_site(str(config_path.with_suffix(".draft.yaml")),
                  apply_overrides=False)
        site = load_site(str(config_path))
        app = EdgeApp(
            site, data_dir=str(root / "live-data"),
            config_path=str(config_path),
            source_factory=lambda camera: DisconnectedSource(
                camera.camera_id, width=camera.width,
                height=camera.height, fps=camera.fps))
        try:
            context = app.api_context(str(config_path))
            assert callable(context.replay_start)
            assert callable(context.replay_get)
        finally:
            app.close()

        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return
        video = root / "sample.mp4"
        subprocess.run([
            ffmpeg, "-y", "-v", "error", "-f", "lavfi",
            "-i", "color=c=black:s=320x240:r=10", "-t", "0.5",
            "-c:v", "mpeg4", str(video),
        ], check=True, timeout=15)
        jobs = ReplayJobs(str(config_path))
        try:
            job = jobs.submit({
                "camera_id": camera_id,
                "scenario": scenario,
                "source": {"type": "file", "path": str(video)},
                "config_ref": "draft",
                "max_frames": 2,
            })
            deadline = time.monotonic() + 20
            while job["status"] in ("queued", "running"):
                assert time.monotonic() < deadline
                time.sleep(0.1)
                job = jobs.get(job["job_id"])
            assert job["status"] == "completed", job["error"]
            assert job["result"]["isolated"] is True
            assert job["result"]["scenario"] == scenario
        finally:
            jobs.close()


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child(sys.argv[2])
        return
    for project in CASES:
        subprocess.run(
            [sys.executable, str(Path(__file__).resolve()),
             "--child", project],
            cwd=str(ROOT), check=True, timeout=40)
    print("PASS: F01/F02 replay and template copies")


if __name__ == "__main__":
    main()
