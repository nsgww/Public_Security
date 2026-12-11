"""Compare raw ONNX detector output ranges between CPU and board EPs."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import cv2
import numpy as np
import onnxruntime as ort


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.perception.onnx_yolo import _raw_yolo_arrays  # noqa: E402


def letterbox(image: np.ndarray, size: int = 640) -> np.ndarray:
    h, w = image.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    dx, dy = (size - nw) // 2, (size - nh) // 2
    canvas[dy:dy + nh, dx:dx + nw] = resized
    return np.ascontiguousarray(
        canvas[:, :, ::-1].transpose(2, 0, 1)[None],
        dtype=np.float32) / 255.0


def summarize(values: np.ndarray) -> dict:
    data = np.asarray(values, dtype=np.float32).reshape(-1)
    finite = data[np.isfinite(data)]
    if not finite.size:
        return {"finite": 0}
    return {
        "finite": int(finite.size),
        "min": round(float(finite.min()), 6),
        "max": round(float(finite.max()), 6),
        "p50": round(float(np.percentile(finite, 50)), 6),
        "p99": round(float(np.percentile(finite, 99)), 6),
        "gt1": int(np.count_nonzero(finite > 1.0)),
        "gt2": int(np.count_nonzero(finite > 2.0)),
        "gt025": int(np.count_nonzero(finite >= 0.25)),
    }


def session(model: str, providers: list[str]):
    options = ort.SessionOptions()
    options.log_severity_level = 3
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    return ort.InferenceSession(
        model, sess_options=options, providers=providers)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--second", type=float, default=0.0)
    args = parser.parse_args()

    cap = cv2.VideoCapture(args.video)
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, args.second) * 1000.0)
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        raise SystemExit("decode_failed")
    blob = letterbox(frame)

    import spacemit_ort  # noqa: F401

    sessions = {
        "CPU": session(args.model, ["CPUExecutionProvider"]),
        "EP": session(
            args.model,
            ["SpaceMITExecutionProvider", "CPUExecutionProvider"]),
    }
    for name, runtime in sessions.items():
        outputs = runtime.run(
            None, {runtime.get_inputs()[0].name: blob})
        print(name, runtime.get_providers())
        for index, output in enumerate(outputs):
            print(
                f"  output[{index}] dtype={output.dtype} "
                f"shape={output.shape} {summarize(output)}")
        try:
            boxes, scores = _raw_yolo_arrays(outputs)
            print(f"  boxes {summarize(boxes)}")
            print(f"  scores {summarize(scores)}")
        except Exception as exc:
            print(f"  decode_error {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
