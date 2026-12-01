"""冒烟 13：板端真实模型（YOLO ONNX + RTMPose），非板端环境自动跳过。"""
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

YOLO = Path("/var/lib/models/yolov8n.q.onnx")
POSE = Path("/var/lib/models/rtmpose-t/end2end.onnx")


def main() -> None:
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        print("models smoke skipped (onnxruntime not available)")
        return
    if not (YOLO.exists() and POSE.exists()):
        print("models smoke skipped (board models not found)")
        return
    from k3edge.domain import Detection, ObjClass
    from k3edge.perception import OnnxYoloDetector, RtmPoseEstimator

    img = np.full((360, 640, 3), 40, dtype=np.uint8)
    img[100:220, 200:440] = 200

    det = OnnxYoloDetector(str(YOLO), threads=8)
    t0 = time.perf_counter()
    dets = det.detect(img)
    det_ms = (time.perf_counter() - t0) * 1000
    assert isinstance(dets, list)

    pose = RtmPoseEstimator(str(POSE), threads=8)
    box = Detection(cls=ObjClass.PERSON, conf=1.0, x=0.3, y=0.2, w=0.4, h=0.6)
    t1 = time.perf_counter()
    res = pose.estimate(img, box)
    pose_ms = (time.perf_counter() - t1) * 1000
    kps = res.get("keypoints", [])
    assert len(kps) == 17 and all(len(k) == 3 for k in kps), res
    print(f"models ok (yolo {det_ms:.0f} ms, pose {pose_ms:.0f} ms)")


if __name__ == "__main__":
    main()
