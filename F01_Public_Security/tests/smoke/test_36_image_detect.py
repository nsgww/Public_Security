"""Smoke 36: uploaded image detection API."""
from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiServer  # noqa: E402
from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import CameraCfg, SiteCfg  # noqa: E402
from k3edge.domain import Detection, ObjClass  # noqa: E402
from k3edge.perception.detector import Detector  # noqa: E402


class FixedDetector(Detector):
    model_version = "fixed-image-model"
    execution_provider = "CPUExecutionProvider"

    def detect(self, image):
        return [Detection(
            ObjClass.PERSON, 0.88, 0.25, 0.30, 0.20, 0.40)]


def main() -> None:
    site = SiteCfg(
        site_id="image-test",
        config_version="test-v1",
        cameras=[CameraCfg(
            "cam-img", "synthetic", scene="f01_gathering",
            width=320, height=180, fps=10)],
    )
    with tempfile.TemporaryDirectory(prefix="k3t36_") as tmp:
        app = EdgeApp(
            site, data_dir=tmp, detector=FixedDetector())
        server = ApiServer(app.api_context(), host="127.0.0.1", port=0)
        server.start()
        try:
            image = np.zeros((180, 320, 3), dtype=np.uint8)
            image[:, :, 2] = 220
            ok, encoded = cv2.imencode(".png", image)
            assert ok
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.port}/api/detect/image",
                data=encoded.tobytes(), method="POST",
                headers={
                    "Content-Type": "image/png",
                    "X-Filename": "test.png",
                })
            with urllib.request.urlopen(req, timeout=10) as response:
                body = json.loads(response.read().decode())
            data = body["data"]
            assert data["width"] == 320 and data["height"] == 180
            assert data["count"] == 1 and data["person_count"] == 1
            assert data["detections"][0]["box"] == [0.25, 0.3, 0.2, 0.4]
            assert data["model_version"] == "fixed-image-model"

            bad = urllib.request.Request(
                f"http://127.0.0.1:{server.port}/api/detect/image",
                data=b"not-an-image", method="POST",
                headers={"Content-Type": "application/octet-stream",
                         "X-Filename": "bad.bin"})
            try:
                urllib.request.urlopen(bad, timeout=10)
                raise AssertionError("invalid image must fail")
            except urllib.error.HTTPError as exc:
                assert exc.code == 400
        finally:
            server.stop()
            app.close()
    print("image detect ok")


if __name__ == "__main__":
    main()
