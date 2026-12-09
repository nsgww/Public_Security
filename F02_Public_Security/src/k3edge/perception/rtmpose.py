"""RTMPose-t ONNX 姿态估计（K3 板端，候选片段触发）。

输入：end2end.onnx，1×3×256×192 float32（RGB，ImageNet 归一化）；
输出：simcc_x [1,17,384]、simcc_y [1,17,512]，17 点 COCO 关键点。
边界：只对检测框裁片推理，不做全帧姿态。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .onnx_yolo import _resize_bilinear

_MEAN = np.array([123.675, 116.28, 103.53], dtype=np.float32) / 255.0
_STD = np.array([58.395, 57.12, 57.375], dtype=np.float32) / 255.0


class RtmPoseEstimator:
    def __init__(self, model_path: str, threads: int = 8, crop_margin: float = 1.25):
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = int(threads)
        so.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            model_path, sess_options=so, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.execution_provider = self.session.get_providers()[0]
        self.model_version = Path(model_path).name
        self.crop_margin = float(crop_margin)

    def estimate(self, image, box) -> dict:
        img = np.asarray(image)
        h, w = img.shape[:2]
        cx = (box.x + box.w / 2) * w
        cy = (box.y + box.h / 2) * h
        bw = box.w * w * self.crop_margin
        bh = box.h * h * self.crop_margin
        x1 = int(max(0, cx - bw / 2))
        y1 = int(max(0, cy - bh / 2))
        x2 = int(min(w, cx + bw / 2))
        y2 = int(min(h, cy + bh / 2))
        if x2 - x1 < 8 or y2 - y1 < 8:
            return {"keypoints": [], "score": 0.0}
        crop = img[y1:y2, x1:x2]
        if crop.ndim == 2:
            crop = np.stack([crop] * 3, axis=-1)
        resized = _resize_bilinear(crop, 192, 256).astype(np.float32) / 255.0
        resized = (resized - _MEAN) / _STD
        blob = np.ascontiguousarray(resized.transpose(2, 0, 1)[None])
        simcc_x, simcc_y = self.session.run(None, {self.input_name: blob})
        if (simcc_x.ndim != 3 or simcc_y.ndim != 3
                or simcc_x.shape[0] != 1 or simcc_y.shape[0] != 1
                or simcc_x.shape[1] != 17 or simcc_y.shape[1] != 17):
            raise RuntimeError(
                f"RTMPose 输出形状不支持: {simcc_x.shape}, {simcc_y.shape}")
        px, py = simcc_x[0], simcc_y[0]       # (17, 384) / (17, 512)
        ix = px.argmax(axis=1)
        iy = py.argmax(axis=1)

        def peak(rows: np.ndarray, idx: np.ndarray) -> np.ndarray:
            values = rows[np.arange(len(idx)), idx].astype(np.float32)
            if rows.min() < 0.0 or rows.max() > 1.0:
                values = 1.0 / (1.0 + np.exp(-np.clip(values, -30, 30)))
            return np.clip(values, 0.0, 1.0)

        conf = np.sqrt(peak(px, ix) * peak(py, iy))
        cw, ch = x2 - x1, y2 - y1
        kx = (ix / 2.0) / 192.0 * cw + x1
        ky = (iy / 2.0) / 256.0 * ch + y1
        points = [[float(kx[i] / w), float(ky[i] / h), float(conf[i])]
                  for i in range(17)]
        return {"keypoints": points, "score": float(conf.mean())}
