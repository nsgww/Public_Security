#!/usr/bin/env python3
"""Compare CPU and SpaceMIT EP outputs on the same decoded video frames."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort


def letterbox(image: np.ndarray, size: int = 640):
    h, w = image.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    dx, dy = (size - nw) // 2, (size - nh) // 2
    canvas[dy:dy + nh, dx:dx + nw] = resized
    blob = np.ascontiguousarray(
        canvas[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
    return blob, scale, dx, dy


def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if not len(a) or not len(b):
        return np.zeros((len(a), len(b)), dtype=float)
    ax1, ay1 = a[:, 0], a[:, 1]
    ax2, ay2 = a[:, 2], a[:, 3]
    bx1, by1 = b[:, 0], b[:, 1]
    bx2, by2 = b[:, 2], b[:, 3]
    ix1 = np.maximum(ax1[:, None], bx1[None, :])
    iy1 = np.maximum(ay1[:, None], by1[None, :])
    ix2 = np.minimum(ax2[:, None], bx2[None, :])
    iy2 = np.minimum(ay2[:, None], by2[None, :])
    inter = np.clip(ix2 - ix1, 0, None) * np.clip(iy2 - iy1, 0, None)
    area_a = np.clip(ax2 - ax1, 0, None) * np.clip(ay2 - ay1, 0, None)
    area_b = np.clip(bx2 - bx1, 0, None) * np.clip(by2 - by1, 0, None)
    return inter / np.clip(area_a[:, None] + area_b[None, :] - inter,
                           1e-6, None)


def create_session(model: str, providers: list[str], threads: int):
    options = ort.SessionOptions()
    options.log_severity_level = 3
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(model, sess_options=options,
                                   providers=providers)
    return session


def raw_outputs(session, input_name: str, blob: np.ndarray):
    started = time.perf_counter()
    outputs = session.run(None, {input_name: blob})
    elapsed = (time.perf_counter() - started) * 1000.0
    return outputs, elapsed


def decode_detections(outputs, scale, dx, dy, source_size, conf: float,
                      iou_threshold: float, valid_classes: set[int]):
    xywh = outputs[0][0].T
    scores = outputs[1][0].T
    class_ids = scores.argmax(axis=1)
    confidences = scores[np.arange(len(class_ids)), class_ids]
    mask = confidences >= conf
    if valid_classes:
        mask &= np.isin(class_ids, list(valid_classes))
    if not mask.any():
        return [], []
    xywh = xywh[mask]
    confidences = confidences[mask]
    class_ids = class_ids[mask]
    source_w, source_h = source_size
    boxes = np.empty_like(xywh)
    boxes[:, 0] = xywh[:, 0] - xywh[:, 2] / 2
    boxes[:, 1] = xywh[:, 1] - xywh[:, 3] / 2
    boxes[:, 2] = xywh[:, 0] + xywh[:, 2] / 2
    boxes[:, 3] = xywh[:, 1] + xywh[:, 3] / 2
    rows = []
    for cls_id in np.unique(class_ids):
        idx = np.nonzero(class_ids == cls_id)[0]
        selected = boxes[idx]
        selected_conf = confidences[idx]
        order = selected_conf.argsort()[::-1]
        keep = []
        while order.size:
            first = int(order[0])
            keep.append(first)
            if order.size == 1:
                break
            rest = order[1:]
            xx1 = np.maximum(selected[first, 0], selected[rest, 0])
            yy1 = np.maximum(selected[first, 1], selected[rest, 1])
            xx2 = np.minimum(selected[first, 2], selected[rest, 2])
            yy2 = np.minimum(selected[first, 3], selected[rest, 3])
            inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
            area_a = np.clip(selected[first, 2] - selected[first, 0], 0, None) * \
                np.clip(selected[first, 3] - selected[first, 1], 0, None)
            area_b = np.clip(selected[rest, 2] - selected[rest, 0], 0, None) * \
                np.clip(selected[rest, 3] - selected[rest, 1], 0, None)
            overlap = inter / np.clip(area_a + area_b - inter, 1e-6, None)
            order = rest[overlap <= iou_threshold]
        for item in keep:
            real_idx = idx[item]
            x1 = np.clip((boxes[real_idx, 0] - dx) / scale, 0, source_w - 1)
            y1 = np.clip((boxes[real_idx, 1] - dy) / scale, 0, source_h - 1)
            x2 = np.clip((boxes[real_idx, 2] - dx) / scale, x1 + 1, source_w)
            y2 = np.clip((boxes[real_idx, 3] - dy) / scale, y1 + 1, source_h)
            rows.append({
                "class_id": int(class_ids[real_idx]),
                "conf": round(float(confidences[real_idx]), 6),
                "box": [float(x1), float(y1), float(x2), float(y2)],
            })
    rows.sort(key=lambda row: row["conf"], reverse=True)
    tensor = np.array([row["box"] for row in rows], dtype=float).reshape(-1, 4)
    return rows, tensor


def compare_rows(cpu_rows, ep_rows, source_size, iou_threshold: float,
                 class_tolerance: float):
    source_w, source_h = source_size
    cpu_boxes = np.array([row["box"] for row in cpu_rows],
                         dtype=float).reshape(-1, 4)
    ep_boxes = np.array([row["box"] for row in ep_rows],
                        dtype=float).reshape(-1, 4)
    matches = []
    used_ep: set[int] = set()
    for ci, cpu_row in enumerate(cpu_rows):
        candidates = []
        for ei, ep_row in enumerate(ep_rows):
            if ei in used_ep:
                continue
            if cpu_row["class_id"] != ep_row["class_id"]:
                continue
            matrix = iou_matrix(cpu_boxes[ci:ci + 1], ep_boxes[ei:ei + 1])
            score = float(matrix[0, 0])
            if score >= iou_threshold:
                candidates.append((score, ei))
        if candidates:
            _, ei = max(candidates, key=lambda item: item[0])
            used_ep.add(ei)
            conf_delta = abs(cpu_row["conf"] - ep_rows[ei]["conf"])
            box = np.abs(np.array(cpu_row["box"]) -
                         np.array(ep_rows[ei]["box"]))
            matches.append({
                "cpu_index": ci,
                "ep_index": ei,
                "class_id": cpu_row["class_id"],
                "conf_cpu": cpu_row["conf"],
                "conf_ep": ep_rows[ei]["conf"],
                "conf_delta": round(conf_delta, 6),
                "iou": round(float(iou_matrix(cpu_boxes[ci:ci + 1],
                                              ep_boxes[ei:ei + 1])[0, 0]), 6),
                "max_xywh_delta_px": round(float(box.max()), 3),
            })
        else:
            matches.append({
                "cpu_index": ci,
                "ep_index": None,
                "class_id": cpu_row["class_id"],
                "conf_cpu": cpu_row["conf"],
                "status": "ep_missed",
            })
    extra = [ei for ei in range(len(ep_rows)) if ei not in used_ep]
    matched = sum(item.get("ep_index") is not None for item in matches)
    pass_rows = all(
        item.get("ep_index") is not None
        and item["iou"] >= iou_threshold
        and item["conf_delta"] <= class_tolerance
        and item["max_xywh_delta_px"] <= 3.0
        for item in matches)
    return {
        "cpu_count": len(cpu_rows),
        "ep_count": len(ep_rows),
        "matched_count": matched,
        "cpu_missed_by_ep": len(matches) - matched,
        "ep_extra_count": len(extra),
        "extra_ep_indices": extra,
        "rows": matches,
        "pass": pass_rows and not extra,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--seconds", nargs="+", type=float, default=[0.0, 2.0, 4.0])
    parser.add_argument("--conf", type=float, default=0.15)
    parser.add_argument("--iou", type=float, default=0.35)
    parser.add_argument("--conf-tolerance", type=float, default=0.05)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--classes", default="0,2,3,5,7")
    parser.add_argument("--output", default="output/ep-consistency.json")
    args = parser.parse_args()

    import spacemit_ort  # registers SpaceMITExecutionProvider

    providers = ["SpaceMITExecutionProvider", "CPUExecutionProvider"]
    cpu_session = create_session(args.model, ["CPUExecutionProvider"],
                                 args.threads)
    ep_session = create_session(args.model, providers, args.threads)
    input_name = cpu_session.get_inputs()[0].name
    valid_classes = {int(item) for item in args.classes.split(",")
                     if item.strip()}

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        raise SystemExit(f"cannot open video: {args.video}")
    report = {
        "schema": "k3-ep-consistency-v1",
        "model": args.model,
        "video": args.video,
        "cpu_active": cpu_session.get_providers(),
        "ep_active": ep_session.get_providers(),
        "thresholds": {
            "conf": args.conf,
            "iou": args.iou,
            "conf_tolerance": args.conf_tolerance,
            "max_xywh_delta_px": 3.0,
        },
        "valid_class_ids": sorted(valid_classes),
        "frames": [],
    }
    all_pass = True
    for second in args.seconds:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, second) * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            report["frames"].append({"second": second, "error": "decode_failed"})
            all_pass = False
            continue
        h, w = frame.shape[:2]
        blob, scale, dx, dy = letterbox(frame)
        cpu_raw, cpu_ms = raw_outputs(cpu_session, input_name, blob)
        ep_raw, ep_ms = raw_outputs(ep_session, input_name, blob)
        max_abs = [round(float(np.max(np.abs(a - b))), 6)
                   for a, b in zip(cpu_raw, ep_raw)]
        cpu_rows, cpu_boxes = decode_detections(
            cpu_raw, scale, dx, dy, (w, h), args.conf, args.iou, valid_classes)
        ep_rows, ep_boxes = decode_detections(
            ep_raw, scale, dx, dy, (w, h), args.conf, args.iou, valid_classes)
        result = compare_rows(
            cpu_rows, ep_rows, (w, h), args.iou, args.conf_tolerance)
        frame_report = {
            "second": second,
            "size": [w, h],
            "inference_ms": {"cpu": round(cpu_ms, 2), "ep": round(ep_ms, 2)},
            "raw_max_abs": max_abs,
            **result,
        }
        report["frames"].append(frame_report)
        all_pass = all_pass and result["pass"]
        print(json.dumps({
            "second": second,
            "cpu": len(cpu_rows),
            "ep": len(ep_rows),
            "matched": result["matched_count"],
            "cpu_missed_by_ep": result["cpu_missed_by_ep"],
            "ep_extra": result["ep_extra_count"],
            "cpu_ms": round(cpu_ms, 1),
            "ep_ms": round(ep_ms, 1),
            "pass": result["pass"],
        }, ensure_ascii=False))
    cap.release()
    report["pass"] = all_pass
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"[consistency] report {output_path}")
    print(f"[consistency] RESULT {'PASS' if all_pass else 'FAIL'}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
