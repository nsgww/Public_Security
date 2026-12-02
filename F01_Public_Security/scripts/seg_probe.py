#!/usr/bin/env python3
"""Run the board's YOLO11s segmentation model on one video frame."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

MODEL = (
    "/app/lg-store/database/models/runtime/cv-action/yolo11s-seg/"
    "yolo11s-seg/yolo11s-seg_trunc.q.onnx"
)
NAMES = {
    0: "person", 1: "bicycle", 2: "car", 3: "motorcycle",
    5: "bus", 7: "truck",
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
    ap.add_argument("--video", default="/opt/Public_Security/data/fence-demo/netease_video.mp4")
    ap.add_argument("--time", type=float, default=3.2)
    ap.add_argument("--conf", type=float, default=0.20)
    ap.add_argument("--output", default="/opt/Public_Security/output/seg-probe")
    args = ap.parse_args()

    frame = _read_frame(args.video, args.time)
    h, w = frame.shape[:2]
    canvas, scale, dx, dy = _letterbox(frame)
    blob = np.ascontiguousarray(
        canvas[:, :, ::-1].transpose(2, 0, 1)[None],
        dtype=np.float32) / 255.0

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
    boxes = np.empty_like(xywh)
    boxes[:, 0] = xywh[:, 0] - xywh[:, 2] / 2
    boxes[:, 1] = xywh[:, 1] - xywh[:, 3] / 2
    boxes[:, 2] = xywh[:, 0] + xywh[:, 2] / 2
    boxes[:, 3] = xywh[:, 1] + xywh[:, 3] / 2
    cls_scores = out[1][0].T
    coeffs = out[2][0].T
    protos = out[3][0]
    cls_ids = cls_scores.argmax(axis=1)
    confs = cls_scores[np.arange(cls_ids.shape[0]), cls_ids]
    valid = np.isin(cls_ids, list(NAMES)) & (confs >= args.conf)

    selected = []
    for cls_id in np.unique(cls_ids[valid]):
        idx = np.nonzero(valid & (cls_ids == cls_id))[0]
        for k in _nms(boxes[idx], confs[idx]):
            selected.append(int(idx[k]))

    proto_h, proto_w = protos.shape[1:]
    mask_coeff = coeffs[selected]
    raw_masks = 1.0 / (1.0 + np.exp(
        -(mask_coeff @ protos.reshape(protos.shape[0], -1))))
    raw_masks = raw_masks.reshape(-1, proto_h, proto_w)

    person_mask_full = np.zeros((h, w), dtype=np.float32)
    overlay = frame.copy()
    detections = []
    for n, i in enumerate(selected):
        bx1, by1, bx2, by2 = boxes[i]
        x1 = int(np.clip((bx1 - dx) / scale, 0, w - 1))
        y1 = int(np.clip((by1 - dy) / scale, 0, h - 1))
        x2 = int(np.clip((bx2 - dx) / scale, x1 + 1, w))
        y2 = int(np.clip((by2 - dy) / scale, y1 + 1, h))
        mx1 = int(np.clip(bx1 * proto_w / 640, 0, proto_w - 1))
        my1 = int(np.clip(by1 * proto_h / 640, 0, proto_h - 1))
        mx2 = int(np.clip(bx2 * proto_w / 640, mx1 + 1, proto_w))
        my2 = int(np.clip(by2 * proto_h / 640, my1 + 1, proto_h))
        local = raw_masks[n, my1:my2, mx1:mx2]
        local = cv2.resize(
            local, (max(1, x2 - x1), max(1, y2 - y1)),
            interpolation=cv2.INTER_LINEAR) > 0.5
        mask = np.zeros((h, w), dtype=bool)
        mask[y1:y2, x1:x2] = local
        if np.any(mask):
            if int(cls_ids[i]) == 0:
                person_mask_full = np.maximum(
                    person_mask_full, mask.astype(np.float32))
        color = (0, 180, 0) if int(cls_ids[i]) == 0 else (255, 140, 0)
        overlay[mask] = (overlay[mask] * 0.55 + np.array(color) * 0.45).astype(np.uint8)
        cv2.rectangle(overlay, (x1, y1), (x2, y2), color, 2)
        label = f"{NAMES.get(int(cls_ids[i]), str(cls_ids[i]))} {confs[i]:.2f}"
        cv2.putText(overlay, label, (x1 + 3, max(18, y1 - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
        detections.append({
            "class": NAMES.get(int(cls_ids[i]), str(cls_ids[i])),
            "confidence": round(float(confs[i]), 4),
            "box": [x1, y1, x2, y2],
            "mask_pixels": int(mask.sum()),
        })

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    image_path = out_dir / "seg-probe.jpg"
    cv2.imwrite(str(image_path), overlay)
    cv2.imwrite(str(out_dir / "seg-mask-person.png"),
                (person_mask_full * 255).astype(np.uint8))
    report = {
        "model": args.model,
        "video": args.video,
        "time_s": args.time,
        "inference_ms": round(infer_ms, 1),
        "detections": detections,
        "output_shape": [list(x.shape) for x in out],
    }
    (out_dir / "seg-probe.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "inference_ms": report["inference_ms"],
        "detections": detections,
        "image": str(image_path),
        "mask": str(out_dir / "seg-mask-person.png"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
