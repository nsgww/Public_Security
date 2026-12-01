"""YOLOv8 ONNX 检测器（K3 板端，CPU EP）。

适用模型：/var/lib/models/yolov8n.q.onnx（输入 1×3×640×640 float32、RGB、0-1，
输出 boxes [1,4,8400] + scores [1,80,8400]，标准 YOLOv8 头）。
边界：预处理/后处理与模型绑定，换模型须同时核对输入尺寸、输出布局与类别表。
"""
from __future__ import annotations

import numpy as np

from ..domain import Detection, ObjClass

# COCO: 0 person, 1 bicycle, 2 car, 3 motorcycle, 5 bus, 7 truck
COCO_TO_OBJ = {
    0: ObjClass.PERSON,
    1: ObjClass.NON_MOTOR,
    2: ObjClass.VEHICLE,
    3: ObjClass.NON_MOTOR,
    5: ObjClass.VEHICLE,
    7: ObjClass.VEHICLE,
}


def _resize_bilinear(img: np.ndarray, new_w: int, new_h: int) -> np.ndarray:
    h, w = img.shape[:2]
    ys = (np.arange(new_h, dtype=np.float32) + 0.5) * (h / new_h) - 0.5
    xs = (np.arange(new_w, dtype=np.float32) + 0.5) * (w / new_w) - 0.5
    y0 = np.clip(np.floor(ys), 0, h - 1).astype(np.int32)
    x0 = np.clip(np.floor(xs), 0, w - 1).astype(np.int32)
    y1 = np.clip(y0 + 1, 0, h - 1)
    x1 = np.clip(x0 + 1, 0, w - 1)
    wy = (ys - y0)[:, None, None]
    wx = (xs - x0)[None, :, None]
    top = img[y0][:, x0] * (1 - wx) + img[y0][:, x1] * wx
    bot = img[y1][:, x0] * (1 - wx) + img[y1][:, x1] * wx
    return (top * (1 - wy) + bot * wy).astype(np.uint8)


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thresh: float) -> list[int]:
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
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
        area_i = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        area_r = (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        iou = inter / np.clip(area_i + area_r - inter, 1e-6, None)
        order = rest[iou <= iou_thresh]
    return keep


class OnnxYoloDetector:
    model_version = "yolov8n-q-onnx"

    def __init__(self, model_path: str, input_size: int = 640,
                 conf: float = 0.25, iou: float = 0.45, threads: int = 8):
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = int(threads)
        so.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            model_path, sess_options=so, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.input_size = int(input_size)
        self.conf = float(conf)
        self.iou = float(iou)
        self.model_path = model_path

    def _letterbox(self, image: np.ndarray) -> tuple[np.ndarray, float, int, int]:
        h, w = image.shape[:2]
        size = self.input_size
        scale = min(size / w, size / h)
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = _resize_bilinear(image, nw, nh)
        canvas = np.full((size, size, 3), 114, dtype=np.uint8)
        dx, dy = (size - nw) // 2, (size - nh) // 2
        canvas[dy:dy + nh, dx:dx + nw] = resized
        return canvas, scale, dx, dy

    def detect(self, image) -> list[Detection]:
        if image is None:
            return []
        img = np.asarray(image)
        if img.ndim == 2:
            img = np.stack([img] * 3, axis=-1)
        h, w = img.shape[:2]
        canvas, scale, dx, dy = self._letterbox(img)
        blob = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None],
                                    dtype=np.float32) / 255.0
        outs = self.session.run(None, {self.input_name: blob})
        boxes_xywh = outs[0][0].T          # (8400, 4)
        cls_scores = outs[1][0].T          # (8400, 80)
        cls_ids = cls_scores.argmax(axis=1)
        confs = cls_scores[np.arange(cls_ids.shape[0]), cls_ids]
        valid_cls = np.isin(cls_ids, list(COCO_TO_OBJ))
        mask = (confs >= self.conf) & valid_cls
        if not mask.any():
            return []
        xywh = boxes_xywh[mask]
        confs = confs[mask]
        cls_ids = cls_ids[mask]
        boxes = np.empty_like(xywh)
        boxes[:, 0] = xywh[:, 0] - xywh[:, 2] / 2
        boxes[:, 1] = xywh[:, 1] - xywh[:, 3] / 2
        boxes[:, 2] = xywh[:, 0] + xywh[:, 2] / 2
        boxes[:, 3] = xywh[:, 1] + xywh[:, 3] / 2
        results: list[Detection] = []
        for cid in np.unique(cls_ids):
            idx = np.nonzero(cls_ids == cid)[0]
            for k in _nms(boxes[idx], confs[idx], self.iou):
                j = idx[k]
                x1 = float(np.clip((boxes[j, 0] - dx) / scale, 0, w - 1))
                y1 = float(np.clip((boxes[j, 1] - dy) / scale, 0, h - 1))
                x2 = float(np.clip((boxes[j, 2] - dx) / scale, 0, w))
                y2 = float(np.clip((boxes[j, 3] - dy) / scale, 0, h))
                if x2 - x1 < 1 or y2 - y1 < 1:
                    continue
                results.append(Detection(
                    cls=COCO_TO_OBJ[int(cid)], conf=float(confs[j]),
                    x=x1 / w, y=y1 / h, w=(x2 - x1) / w, h=(y2 - y1) / h))
        results.sort(key=lambda d: d.conf, reverse=True)
        return results
