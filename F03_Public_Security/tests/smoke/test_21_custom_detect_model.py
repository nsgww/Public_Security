"""Smoke 21: board custom 16-class detector metadata and tensor contract."""
import json
from pathlib import Path

MODEL = Path("/opt/Public_Security/models/best/best.q.onnx")
NAMES = Path("/opt/Public_Security/models/best/best.q.onnx.names")


def main() -> None:
    try:
        import onnxruntime as ort
    except ImportError:
        print("custom detector skipped (onnxruntime not available)")
        return
    if not (MODEL.exists() and NAMES.exists()):
        print("custom detector skipped (board model not found)")
        return
    names = json.loads(NAMES.read_text(encoding="utf-8"))
    assert len(names) == 16, names
    assert names["7"] == "护栏", names
    session = ort.InferenceSession(
        str(MODEL), providers=["CPUExecutionProvider"])
    assert tuple(session.get_inputs()[0].shape) == (1, 3, 640, 640)
    shapes = [tuple(x.shape) for x in session.get_outputs()]
    assert shapes == [(1, 4, 8400), (1, 16, 8400)], shapes
    print("custom detector ok", shapes)


if __name__ == "__main__":
    main()
