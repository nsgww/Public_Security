#!/usr/bin/env python3
"""Probe the road/fence custom ONNX detector on one video frame."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

MODEL = "/opt/Public_Security/models/best/best.q.onnx"
NAMES = "/opt/Public_Security/models/best/best.q.onnx.names"
LABELS = {
    0: "pothole", 1: "crack", 2: "patch", 3: "unpaved",
    4: "speed_bump", 5: "road_sign", 6: "traffic_light",
    7: "guardrail", 8: "crosswalk", 9: "lane_marking",
    10: "manhole", 11: "drain", 12: "vehicle",
    13: "motorcycle", 14: "construction", 15: "plate",
}


def _letterbox(image: np.ndarray, size: int = 640):
    h, w = image.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    dx, dy = (size - nw) // 2, (size - nh) // 2
    canvas[dy:dy + nh, dx:dx + nw] = resized
    return canvas, scale, dx, dy


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float = 0.45):
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        ai = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        ar = (boxes[rest, 2] - boxes[rest, 0]) * (
            boxes[rest, 3] - boxes[rest, 1])
        iou = inter / np.clip(ai + ar - inter, 1e-6, None)
        order = rest[iou <= iou_thr]
    return keep


def _read_frame(video: str, second: float) -> np.ndarray:
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        raise SystemExit(f"cannot open video: {video}")
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, second) * 1000.0)
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        raise SystemExit(f"cannot decode frame at {second}s")
    return frame


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--names", default=NAMES)
    ap.add_argument("--video", default="/opt/Public_Security/data/fence-demo/netease_video.mp4")
    ap.add_argument("--time", type=float, default=3.2)
    ap.add_argument("--conf", type=float, default=0.20)
    ap.add_argument("--bgr", action="store_true",
                    help="test models exported with OpenCV BGR input")
    ap.add_argument("--no-normalize", action="store_true",
                    help="test models expecting 0-255 float input")
    ap.add_argument("--roi", default="",
                    help="normalized crop x1,y1,x2,y2 before inference")
    ap.add_argument("--output", default="/opt/Public_Security/output/custom-detect-probe")
    args = ap.parse_args()

    names_raw = json.loads(Path(args.names).read_text(encoding="utf-8"))
    names = {int(k): v for k, v in names_raw.items()}
    frame = _read_frame(args.video, args.time)
    if args.roi:
        x1, y1, x2, y2 = [float(v) for v in args.roi.split(",")]
        h0, w0 = frame.shape[:2]
        frame = frame[
            int(y1 * h0):int(y2 * h0), int(x1 * w0):int(x2 * w0)].copy()
    h, w = frame.shape[:2]
    canvas, scale, dx, dy = _letterbox(frame)
    image = canvas if args.bgr else canvas[:, :, ::-1]
    blob = np.ascontiguousarray(
        image.transpose(2, 0, 1)[None], dtype=np.float32)
    if not args.no_normalize:
        blob /= 255.0

    options = ort.SessionOptions()
    options.intra_op_num_threads = 8
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(
        args.model, sess_options=options, providers=["CPUExecutionProvider"])
    input_name = session.get_inputs()[0].name
    started = time.perf_counter()
    out = session.run(None, {input_name: blob})
    infer_ms = (time.perf_counter() - started) * 1000.0

    xywh = out[0][0].T
    scores = out[1][0].T
    boxes = np.empty_like(xywh)
    boxes[:, 0] = xywh[:, 0] - xywh[:, 2] / 2
    boxes[:, 1] = xywh[:, 1] - xywh[:, 3] / 2
    boxes[:, 2] = xywh[:, 0] + xywh[:, 2] / 2
    boxes[:, 3] = xywh[:, 1] + xywh[:, 3] / 2
    cls_ids = scores.argmax(axis=1)
    confs = scores[np.arange(cls_ids.shape[0]), cls_ids]
    valid = confs >= args.conf

    selected = []
    for cls_id in np.unique(cls_ids[valid]):
        idx = np.nonzero(valid & (cls_ids == cls_id))[0]
        for k in _nms(boxes[idx], confs[idx]):
            selected.append((int(idx[k]), int(cls_id)))

    overlay = frame.copy()
    rows = []
    for i, cls_id in selected:
        x1, y1, x2, y2 = boxes[i]
        x1 = int(np.clip((x1 - dx) / scale, 0, w - 1))
        y1 = int(np.clip((y1 - dy) / scale, 0, h - 1))
        x2 = int(np.clip((x2 - dx) / scale, x1 + 1, w))
        y2 = int(np.clip((y2 - dy) / scale, y1 + 1, h))
        color = (30, 180, 40) if cls_id == 7 else (35, 150, 245)
        cv2.rectangle(overlay, (x1, y1), (x2, y2), color, 2)
        label = f"{LABELS.get(cls_id, str(cls_id))} {confs[i]:.2f}"
        cv2.putText(overlay, label, (x1 + 3, max(18, y1 - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
        rows.append({
            "class_id": cls_id,
            "class_name": names.get(cls_id, str(cls_id)),
            "label": LABELS.get(cls_id, str(cls_id)),
            "confidence": round(float(confs[i]), 4),
            "box": [x1, y1, x2, y2],
        })

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    image_path = out_dir / "custom-detect.jpg"
    cv2.imwrite(str(image_path), overlay)
    report = {
        "model": args.model,
        "names": names,
        "video": args.video,
        "time_s": args.time,
        "inference_ms": round(infer_ms, 1),
        "detections": rows,
    }
    (out_dir / "custom-detect.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "inference_ms": report["inference_ms"],
        "detections": rows,
        "image": str(image_path),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
