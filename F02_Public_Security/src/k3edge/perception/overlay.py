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
        for det in detections:
            x1 = max(0, min(w - 1, int(round(det.x * w))))
            y1 = max(0, min(h - 1, int(round(det.y * h))))
            x2 = max(x1 + 1, min(w, int(round((det.x + det.w) * w))))
            y2 = max(y1 + 1, min(h, int(round((det.y + det.h) * h))))
            rgb_color = _RGB.get(det.cls, (230, 230, 230))
            bgr = rgb_color[::-1]
            cv2.rectangle(canvas, (x1, y1), (x2, y2), bgr, 2)
            label = f"{det.cls.value} {det.conf:.2f}"
            (tw, th), _ = cv2.getTextSize(
                label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            ty = max(th + 5, y1)
            label_x = x1 if x1 + tw + 6 <= w else max(0, x2 - tw - 6)
            cv2.rectangle(canvas, (label_x, ty - th - 5),
                          (min(w, label_x + tw + 6), ty), bgr, -1)
            cv2.putText(canvas, label, (label_x + 3, ty - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (12, 18, 28), 1,
                        cv2.LINE_AA)
        header = f"YOLO {len(detections)} target(s)  {inference_ms:.0f} ms"
        cv2.rectangle(canvas, (8, 8), (min(w - 8, 300), 36),
                      (10, 18, 30), -1)
        cv2.putText(canvas, header, (14, 29), cv2.FONT_HERSHEY_SIMPLEX,
                    0.55, (110, 235, 165), 1, cv2.LINE_AA)
        return cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    except (ImportError, AttributeError, TypeError, ValueError):
        out = rgb.copy()
        for det in detections:
            _box(out, det, _RGB.get(det.cls, (230, 230, 230)))
        return out
