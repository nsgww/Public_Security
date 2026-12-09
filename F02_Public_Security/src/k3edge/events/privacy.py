"""证据图像隐私处理；始终处理副本，不修改推理源帧。"""
from __future__ import annotations

from typing import Any

import numpy as np

from ..domain import ObjClass


_PERSON = {ObjClass.PERSON, "person"}
_VEHICLE = {ObjClass.VEHICLE, "vehicle"}
_NON_MOTOR = {
    ObjClass.NON_MOTOR, "non_motor", "non-motor", "bicycle", "motorcycle",
}


def _pixelate(image: np.ndarray, box: tuple[int, int, int, int],
              block_size: int = 12) -> bool:
    """用块均值强像素化一个已裁剪区域。"""
    left, top, right, bottom = box
    if right - left < 2 or bottom - top < 2:
        return False
    region = image[top:bottom, left:right]
    block = max(4, int(block_size))
    for y in range(0, region.shape[0], block):
        for x in range(0, region.shape[1], block):
            tile = region[y:y + block, x:x + block]
            tile[...] = tile.reshape(-1, tile.shape[-1]).mean(
                axis=0).astype(region.dtype)
    return True


def _box_from_detection(detection: Any, width: int, height: int):
    """提取像素 xyxy；x/y/w/h 明确按归一化坐标解释，box 按像素解释。"""
    try:
        if all(hasattr(detection, name) for name in ("x", "y", "w", "h")):
            x1 = float(detection.x) * width
            y1 = float(detection.y) * height
            x2 = (float(detection.x) + float(detection.w)) * width
            y2 = (float(detection.y) + float(detection.h)) * height
        else:
            x1, y1, x2, y2 = [
                float(value) for value in getattr(detection, "box")[:4]]
    except (AttributeError, TypeError, ValueError, IndexError):
        return None
    left = max(0, min(width, int(np.floor(min(x1, x2)))))
    right = max(0, min(width, int(np.ceil(max(x1, x2)))))
    top = max(0, min(height, int(np.floor(min(y1, y2)))))
    bottom = max(0, min(height, int(np.ceil(max(y1, y2)))))
    if right - left < 2 or bottom - top < 2:
        return None
    return left, top, right, bottom


def protect_privacy(image, detections, policy: str = "strict",
                    min_box_px: int = 2):
    """返回 ``(脱敏副本, 区域列表)``，支持人员、车辆和非机动车。"""
    if image is None:
        return image, []
    if policy not in ("strict", "balanced"):
        raise ValueError("privacy policy must be 'strict' or 'balanced'")
    result = np.array(image, copy=True)
    if result.ndim < 3 or result.shape[0] < 2 or result.shape[1] < 2:
        return result, []
    height, width = result.shape[:2]
    regions = []
    for detection in detections or []:
        cls = getattr(detection, "cls", None)
        if cls in _PERSON:
            kind = "person"
        elif cls in _VEHICLE:
            kind = "vehicle"
        elif cls in _NON_MOTOR:
            kind = "non_motor"
        else:
            continue
        box = _box_from_detection(detection, width, height)
        if box is None:
            continue
        left, top, right, bottom = box
        if right - left < min_box_px or bottom - top < min_box_px:
            continue
        if policy == "balanced":
            box_height = bottom - top
            if kind == "person":
                padding = max(2, int(round(box_height * 0.06)))
                bottom = min(bottom, top + int(round(box_height * 0.42)))
                left, right = max(0, left - padding), min(width, right + padding)
                top = max(0, top - padding)
            else:
                top = top + int(round(box_height * 0.55))
        protected_box = (left, top, right, bottom)
        if _pixelate(result, protected_box):
            regions.append({"kind": kind, "box": list(protected_box)})
    return result, regions


def protect_people(image, detections, region_ratio: float = 0.38,
                   min_box_px: int = 12):
    """兼容旧接口：人员顶部区域脱敏，并继续返回纯坐标列表。"""
    if image is None:
        return image, []
    result = np.array(image, copy=True)
    height, width = result.shape[:2]
    protected = []
    for detection in detections or []:
        if getattr(detection, "cls", None) not in _PERSON:
            continue
        box = _box_from_detection(detection, width, height)
        if box is None:
            continue
        left, top, right, bottom = box
        if right - left < min_box_px or bottom - top < min_box_px:
            continue
        head = (left, top, right, min(
            bottom, top + int(round((bottom - top) * region_ratio))))
        if _pixelate(result, head):
            protected.append(list(head))
    return result, protected
