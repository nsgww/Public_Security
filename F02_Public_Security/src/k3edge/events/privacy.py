"""轻量证据脱敏：模糊人员头部区域，不修改分析源帧。"""
from __future__ import annotations

import numpy as np

from ..domain import ObjClass


def _blur_box(image: np.ndarray, box, passes: int = 3) -> None:
    height, width = image.shape[:2]
    try:
        x1, y1, x2, y2 = [float(v) for v in box[:4]]
    except (TypeError, ValueError):
        return
    left = max(0, min(width, int(x1)))
    right = max(left, min(width, int(x2)))
    top = max(0, min(height, int(y1)))
    bottom = max(top, min(height, int(y2)))
    if right - left < 2 or bottom - top < 2:
        return
    region = image[top:bottom, left:right].astype(np.float32)
    for _ in range(max(1, passes)):
        padded = np.pad(region, ((1, 1), (1, 1), (0, 0)), mode="edge")
        region = (
            padded[:-2, 1:-1] + padded[2:, 1:-1]
            + padded[1:-1, :-2] + padded[1:-1, 2:]
            + padded[1:-1, 1:-1]
        ) / 5.0
    image[top:bottom, left:right] = np.clip(region, 0, 255).astype(np.uint8)


def protect_people(image, detections, region_ratio: float = 0.38,
                   min_box_px: int = 12):
    """返回脱敏副本和已处理框；只模糊人员框上部。"""
    if image is None:
        return image, []
    result = np.array(image, copy=True)
    protected = []
    image_height, image_width = result.shape[:2]
    for detection in detections or []:
        if getattr(detection, "cls", None) not in (ObjClass.PERSON, "person"):
            continue
        try:
            box = getattr(detection, "box", None)
            if box is not None:
                x1, y1, x2, y2 = box
            else:
                x1 = float(detection.x) * image_width
                y1 = float(detection.y) * image_height
                x2 = (float(detection.x) + float(detection.w)) * image_width
                y2 = (float(detection.y) + float(detection.h)) * image_height
        except (AttributeError, TypeError, ValueError):
            continue
        box_height = float(y2) - float(y1)
        box_width = float(x2) - float(x1)
        if box_height < min_box_px or box_width < min_box_px:
            continue
        head_box = (x1, y1, x2, y1 + box_height * region_ratio)
        _blur_box(result, head_box)
        protected.append([int(x1), int(y1), int(x2),
                          int(y1 + box_height * region_ratio)])
    return result, protected
