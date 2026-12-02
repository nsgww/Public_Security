"""Smoke 18: detection replay overlay and per-source detection metrics."""
import tempfile
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.domain import Detection, Frame, ObjClass  # noqa: E402
from k3edge.perception.overlay import annotate_detections  # noqa: E402


class FakeDetector:
    model_version = "fake-yolo"

    def detect(self, image):
        return [Detection(ObjClass.PERSON, 0.91, 0.20, 0.15, 0.30, 0.60)]


class FakeSource:
    def __init__(self, camera_id):
        self.camera_id = camera_id

    def open(self):
        return None

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 4.0}

    def close(self):
        return None


def main() -> None:
    image = np.zeros((90, 160, 3), dtype=np.uint8)
    det = Detection(ObjClass.PERSON, 0.91, 0.20, 0.15, 0.30, 0.60)
    annotated = annotate_detections(image, [det], inference_ms=42.0)
    assert annotated.shape == image.shape
    assert not np.array_equal(annotated, image)
    assert not np.any(image), "overlay must not mutate the source frame"

    site = load_site(str(ROOT / "config" / "site.detect.yaml"))
    with tempfile.TemporaryDirectory(prefix="k3t18_") as tmp:
        app = EdgeApp(
            site, data_dir=tmp, detector=FakeDetector(),
            source_factory=lambda cam: FakeSource(cam.camera_id))
        pipe = app._pipes[0]
        frame = Frame(seq=1, ts=100.0, mono=0.0, image=image,
                      source_id="cam-scene", width=160, height=90)
        app.process_frame(pipe, frame)
        source = app.health_snapshot()["sources"][0]
        assert source["detections_last"] == 1, source
        assert source["person_count"] == 1, source
        assert source["detector_model"] == "fake-yolo", source
        assert source["inference_ms"] >= 0, source
        app.close()
    print("detection replay ok")


if __name__ == "__main__":
    main()
