"""Diagnose privacy masks on a live MJPEG preview frame."""
from __future__ import annotations

import argparse
import io
import urllib.request

import cv2
import numpy as np


ROOT = (
    __import__("pathlib").Path(__file__).resolve().parents[1]
    / "F02_Public_Security"
)
import sys  # noqa: E402

sys.path.insert(0, str(ROOT / "src"))
from k3edge.events.privacy import protect_privacy  # noqa: E402
from k3edge.perception.privacy_detector import PrivacyDetection  # noqa: E402


class _Object:
    def __init__(self, cls, box):
        self.cls = cls
        self.box = box


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    request = urllib.request.Request(args.url, headers={"X-Token": "demo-admin-token"})
    data = urllib.request.urlopen(request, timeout=10).read()
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise SystemExit("decode_failed")
    h, w = image.shape[:2]
    face = PrivacyDetection("face", (int(w * 0.3), int(h * 0.12),
                                     int(w * 0.48), int(h * 0.35)), 0.9)
    person = _Object(
        "person",
        (int(w * 0.27), int(h * 0.08), int(w * 0.55), int(h * 0.75)))
    for name, detections in (("face", [face]), ("person", [person])):
        out, regions = protect_privacy(
            image, detections, policy="balanced")
        cv2.imwrite(args.output.replace(".jpg", f"-{name}.jpg"), out)
        print(name, regions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
