"""检测器适配层。

Detector 是稳定接口：NPU 真实模型（M2）与演示用 BlobDetector 都实现它。
模型版本随结果上报（model_version），便于事件溯源与验收分层统计。
"""
from __future__ import annotations

from typing import Protocol

import numpy as np

from ..domain import Detection, ObjClass


class Detector(Protocol):
    model_version: str

    def detect(self, image: np.ndarray) -> list[Detection]: ...


def _components(mask: np.ndarray) -> list[list[tuple[int, int]]]:
    """8 连通域标记（亮斑像素量小，BFS 足够快）。"""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    comps: list[list[tuple[int, int]]] = []
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]
        seen[y0, x0] = True
        pts: list[tuple[int, int]] = []
        while stack:
            y, x = stack.pop()
            pts.append((y, x))
            for ny in (y - 1, y, y + 1):
                if ny < 0 or ny >= h:
                    continue
                for nx in (x - 1, x, x + 1):
                    if 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        comps.append(pts)
    return comps


class BlobDetector:
    """演示检测器：亮度阈值 + 连通域，只服务合成场景。

    面积(降采样后像素) >= vehicle_area 判为车辆，否则行人。
    """

    model_version = "blob-demo-1"

    def __init__(self, thresh: int = 60, scale: int = 2,
                 min_area: int = 10, vehicle_area: int = 100):
        self.thresh = thresh
        self.scale = scale
        self.min_area = min_area
        self.vehicle_area = vehicle_area

    def detect(self, image: np.ndarray) -> list[Detection]:
        gray = image.astype(np.float32).mean(axis=2)
        small = gray[:: self.scale, :: self.scale]
        mask = small > self.thresh
        sh, sw = small.shape
        dets: list[Detection] = []
        for pts in _components(mask):
            area = len(pts)
            if area < self.min_area:
                continue
            ys = [p[0] for p in pts]
            xs = [p[1] for p in pts]
            x0, x1 = min(xs), max(xs) + 1
            y0, y1 = min(ys), max(ys) + 1
            cls = ObjClass.VEHICLE if area >= self.vehicle_area else ObjClass.PERSON
            dets.append(Detection(
                cls=cls, conf=0.90,
                x=x0 / sw, y=y0 / sh, w=(x1 - x0) / sw, h=(y1 - y0) / sh,
            ))
        return dets
