"""Draw detection results onto an RGB frame for replay and evaluation."""
from __future__ import annotations

import numpy as np

from ..domain import Detection, ObjClass

_RGB = {
    ObjClass.PERSON: (41, 210, 120),
    ObjClass.VEHICLE: (66, 145, 255),
    ObjClass.NON_MOTOR: (255, 176, 55),
}


def _box(image: np.ndarray, det: Detection, color: tuple[int, int, int],
         thickness: int = 2) -> None:
    h, w = image.shape[:2]
    x1 = max(0, min(w - 1, int(round(det.x * w))))
    y1 = max(0, min(h - 1, int(round(det.y * h))))
    x2 = max(x1 + 1, min(w, int(round((det.x + det.w) * w))))
    y2 = max(y1 + 1, min(h, int(round((det.y + det.h) * h))))
    image[y1:min(y1 + thickness, y2), x1:x2] = color
    image[max(y2 - thickness, y1):y2, x1:x2] = color
    image[y1:y2, x1:min(x1 + thickness, x2)] = color
    image[y1:y2, max(x2 - thickness, x1):x2] = color


def _pillow_annotate(image: np.ndarray, detections: list[Detection],
                     inference_ms: float) -> np.ndarray:
    from PIL import Image, ImageDraw, ImageFont

    canvas = Image.fromarray(image, mode="RGB")
    draw = ImageDraw.Draw(canvas)
    h, w = image.shape[:2]
    font_size = max(10, int(round(min(w, h) / 55.0)))
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", font_size)
    except OSError:
        font = ImageFont.load_default()
    thickness = 2 if font_size >= 18 else 1

    for det in detections:
        x1 = max(0, min(w - 1, int(round(det.x * w))))
        y1 = max(0, min(h - 1, int(round(det.y * h))))
        x2 = max(x1 + 1, min(w, int(round((det.x + det.w) * w))))
        y2 = max(y1 + 1, min(h, int(round((det.y + det.h) * h))))
        color = _RGB.get(det.cls, (230, 230, 230))
        draw.rectangle((x1, y1, x2, y2), outline=color, width=thickness)
        label = f"{det.cls.value} {det.conf:.2f}"
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        ty = max(th + 5, y1)
        label_x = x1 if x1 + tw + 6 <= w else max(0, x2 - tw - 6)
        draw.rectangle(
            (label_x, ty - th - 5, min(w, label_x + tw + 6), ty),
            fill=color,
        )
        draw.text((label_x + 3, ty - th - 3), label, fill=(12, 18, 28),
                  font=font)

    header = f"YOLO {len(detections)} target(s)  {inference_ms:.0f} ms"
    bbox = draw.textbbox((0, 0), header, font=font)
    header_w = bbox[2] - bbox[0]
    header_h = bbox[3] - bbox[1]
    draw.rectangle((8, 8, min(w - 8, 22 + header_w), 18 + header_h),
                   fill=(10, 18, 30))
    draw.text((14, 14), header, fill=(110, 235, 165), font=font)
    return np.asarray(canvas, dtype=np.uint8)


def annotate_detections(image, detections: list[Detection],
                        inference_ms: float = 0.0) -> np.ndarray:
    """Return a copy with boxes, class/confidence labels and a result header."""
    rgb = np.asarray(image, dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("detection preview must be HxWx3")

    try:
        import cv2

        canvas = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        h, w = canvas.shape[:2]
        font_scale = max(0.65, min(1.05, min(w, h) / 720.0))
        font_thickness = 2 if font_scale >= 0.8 else 1
        for det in detections:
            x1 = max(0, min(w - 1, int(round(det.x * w))))
            y1 = max(0, min(h - 1, int(round(det.y * h))))
            x2 = max(x1 + 1, min(w, int(round((det.x + det.w) * w))))
            y2 = max(y1 + 1, min(h, int(round((det.y + det.h) * h))))
            rgb_color = _RGB.get(det.cls, (230, 230, 230))
            bgr = rgb_color[::-1]
            cv2.rectangle(canvas, (x1, y1), (x2, y2), bgr, font_thickness)
            label = f"{det.cls.value} {det.conf:.2f}"
            (tw, th), _ = cv2.getTextSize(
                label, cv2.FONT_HERSHEY_SIMPLEX, font_scale,
                font_thickness)
            ty = max(th + 5, y1)
            label_x = x1 if x1 + tw + 6 <= w else max(0, x2 - tw - 6)
            cv2.rectangle(canvas, (label_x, ty - th - 5),
                          (min(w, label_x + tw + 6), ty), bgr, -1)
            cv2.putText(canvas, label, (label_x + 3, ty - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, font_scale,
                        (12, 18, 28), font_thickness,
                        cv2.LINE_AA)
        header = f"YOLO {len(detections)} target(s)  {inference_ms:.0f} ms"
        (header_w, header_h), _ = cv2.getTextSize(
            header, cv2.FONT_HERSHEY_SIMPLEX, font_scale, font_thickness)
        cv2.rectangle(canvas, (8, 8),
                      (min(w - 8, 22 + header_w), 18 + header_h),
                      (10, 18, 30), -1)
        cv2.putText(canvas, header, (14, 14 + header_h),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    font_scale, (110, 235, 165), font_thickness, cv2.LINE_AA)
        return cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    except (ImportError, AttributeError, TypeError, ValueError):
        try:
            return _pillow_annotate(rgb, detections, inference_ms)
        except (ImportError, OSError, AttributeError, TypeError, ValueError):
            out = rgb.copy()
            for det in detections:
                _box(out, det, _RGB.get(det.cls, (230, 230, 230)))
            return out
