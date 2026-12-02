"""Smoke 38: F01 exclusion zones suppress person boxes and counts."""
from __future__ import annotations

import tempfile
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import CameraCfg, ScenarioCfg, SiteCfg, ZoneCfg  # noqa: E402
from k3edge.domain import Detection, Frame, ObjClass  # noqa: E402
from k3edge.perception.detector import Detector  # noqa: E402


class FixedDetector(Detector):
    model_version = "exclude-test-model"

    def detect(self, image):
        return [
            Detection(ObjClass.PERSON, 0.95, 0.15, 0.10, 0.10, 0.10),
            Detection(ObjClass.PERSON, 0.91, 0.75, 0.75, 0.10, 0.10),
            Detection(ObjClass.PERSON, 0.90, 0.35, 0.05, 0.15, 0.40),
            Detection(ObjClass.VEHICLE, 0.88, 0.15, 0.10, 0.10, 0.10),
        ]


class FakeSource:
    def __init__(self, camera_id):
        self.camera_id = camera_id

    def open(self):
        return None

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def close(self):
        return None


def main() -> None:
    site = SiteCfg(
        site_id="exclude-test",
        config_version="test-v1",
        cameras=[CameraCfg(
            "cam-f01", "synthetic", width=100, height=100, fps=1)],
        scenarios=[ScenarioCfg(
            "F01", "cam-f01", "test-v1",
            zones=[
                ZoneCfg(
                    "监测区", "polygon",
                    [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
                    {"category": "watch"}),
                ZoneCfg(
                    "排除区", "rect",
                    [[0.0, 0.0], [0.4, 0.0],
                     [0.4, 0.4], [0.0, 0.4]],
                    {"category": "exclude", "exclude": True}),
            ],
            params={"warn_n": 99, "esc_n": 99})],
        models={"vlm": {"enabled": False}},
        evidence={"enabled": False},
    )
    with tempfile.TemporaryDirectory(prefix="k3t38_") as tmp:
        app = EdgeApp(
            site, data_dir=tmp, detector=FixedDetector(),
            source_factory=lambda camera: FakeSource(camera.camera_id))
        try:
            pipe = app._pipes[0]
            frame = Frame(
                seq=1, ts=100.0, mono=0.0,
                image=np.zeros((100, 100, 3), dtype=np.uint8),
                source_id="cam-f01", width=100, height=100)
            app.process_frame(pipe, frame, pipe["source"])

            data = app.detections_for_camera("cam-f01")
            assert data["excluded_count"] == 2, data
            assert len(data["detections"]) == 2, data
            classes = [item["class"] for item in data["detections"]]
            assert classes == ["person", "vehicle"], classes

            source = app.health_snapshot()["sources"][0]
            assert source["detections_last"] == 2, source
            assert source["person_count"] == 1, source
            assert source["vehicle_count"] == 1, source
            assert source["excluded_last"] == 2, source
        finally:
            app.close()
    print("f01 exclude detections ok")


if __name__ == "__main__":
    main()
