"""Deterministic dependency-free detection overlay rendering."""
from __future__ import annotations

import numpy as np

from ..domain import Detection, ObjClass

_RGB = {
    ObjClass.PERSON: (41, 210, 120),
    ObjClass.VEHICLE: (66, 145, 255),
    ObjClass.NON_MOTOR: (255, 176, 55),
}

_FONT = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("11111", "00100", "00100", "00100", "00100", "00100", "11111"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "10000", "11110", "00001", "00001", "11110"),
    "6": ("01110", "10000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    "_": ("00000", "00000", "00000", "00000", "00000", "00000", "11111"),
    "(": ("00010", "00100", "01000", "01000", "01000", "00100", "00010"),
    ")": ("01000", "00100", "00010", "00010", "00010", "00100", "01000"),
}


def _draw_rect(image: np.ndarray, x1: int, y1: int, x2: int, y2: int,
               color: tuple[int, int, int], thickness: int = 1) -> None:
    h, w = image.shape[:2]
    x1, x2 = max(0, min(w, x1)), max(0, min(w, x2))
    y1, y2 = max(0, min(h, y1)), max(0, min(h, y2))
    if x2 <= x1 or y2 <= y1:
        return
    if thickness < 0:
        image[y1:y2, x1:x2] = color
        return
    t = max(1, int(thickness))
    image[y1:min(y2, y1 + t), x1:x2] = color
    image[max(y1, y2 - t):y2, x1:x2] = color
    image[y1:y2, x1:min(x2, x1 + t)] = color
    image[y1:y2, max(x1, x2 - t):x2] = color


def _text_width(text: str, scale: int) -> int:
    return max(0, len(text) * 6 * scale - scale)


def _draw_text(image: np.ndarray, x: int, y: int, text: str, scale: int,
               color: tuple[int, int, int]) -> None:
    h, w = image.shape[:2]
    cursor = int(x)
    for char in str(text).upper():
        glyph = _FONT.get(char)
        if glyph is not None:
            for row, pixels in enumerate(glyph):
                for col, bit in enumerate(pixels):
                    if bit != "1":
                        continue
                    px = cursor + col * scale
                    py = y + row * scale
                    if 0 <= px < w and 0 <= py < h:
                        image[py:min(h, py + scale),
                              px:min(w, px + scale)] = color
        cursor += 6 * scale


def annotate_detections(image, detections: list[Detection],
                        inference_ms: float = 0.0) -> np.ndarray:
    """Return a copy with deterministic boxes, labels and result header."""
    rgb = np.asarray(image, dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("detection preview must be HxWx3")
    canvas = np.array(rgb, copy=True)
    h, w = canvas.shape[:2]
    scale = max(2, min(3, int(round(min(w, h) / 360.0))))
    line_h = 7 * scale

    for det in detections:
        x1 = max(0, min(w - 1, int(round(det.x * w))))
        y1 = max(0, min(h - 1, int(round(det.y * h))))
        x2 = max(x1 + 1, min(w, int(round((det.x + det.w) * w))))
        y2 = max(y1 + 1, min(h, int(round((det.y + det.h) * h))))
        color = _RGB.get(det.cls, (230, 230, 230))
        _draw_rect(canvas, x1, y1, x2, y2, color, 2)

        label = f"{det.cls.value.upper()} {det.conf:.2f}"
        label_w = _text_width(label, scale)
        label_h = line_h + 4
        label_x = x1 if x1 + label_w + 6 <= w else max(0, x2 - label_w - 6)
        label_y = max(0, y1 - label_h)
        _draw_rect(canvas, label_x, label_y,
                   min(w, label_x + label_w + 6), label_y + label_h,
                   color, -1)
        _draw_text(canvas, label_x + 3, label_y + 2, label,
                   scale, (12, 18, 28))

    header = f"YOLO {len(detections)} TARGET(S)  {inference_ms:.0f} MS"
    header_h = line_h + 6
    header_w = _text_width(header, scale) + 12
    _draw_rect(canvas, 8, 8, min(w - 8, 8 + header_w), 8 + header_h,
               (10, 18, 30), -1)
    _draw_text(canvas, 14, 11, header, scale, (110, 235, 165))
    return canvas
