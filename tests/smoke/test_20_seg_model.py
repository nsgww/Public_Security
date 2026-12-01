"""Smoke 20: board YOLO11s instance-segmentation model can load and infer."""
from pathlib import Path

import numpy as np

MODEL = Path(
    "/app/lg-store/database/models/runtime/cv-action/yolo11s-seg/"
    "yolo11s-seg/yolo11s-seg_trunc.q.onnx"
)


def main() -> None:
    try:
        import onnxruntime as ort
    except ImportError:
        print("seg model skipped (onnxruntime not available)")
        return
    if not MODEL.exists():
        print("seg model skipped (board model not found)")
        return

    session = ort.InferenceSession(
        str(MODEL), providers=["CPUExecutionProvider"])
    input_name = session.get_inputs()[0].name
    zeros = np.zeros((1, 3, 640, 640), dtype=np.float32)
    outputs = session.run(None, {input_name: zeros})
    shapes = [tuple(x.shape) for x in outputs]
    assert shapes[0] == (1, 4, 8400), shapes
    assert shapes[1] == (1, 80, 8400), shapes
    assert shapes[2] == (1, 32, 8400), shapes
    assert shapes[3] == (1, 32, 160, 160), shapes
    print("seg model ok", shapes)


if __name__ == "__main__":
    main()
