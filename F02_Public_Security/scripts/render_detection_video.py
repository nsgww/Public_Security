#!/usr/bin/env python3
"""Render smooth 25 FPS video from a low-rate detection report."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.domain import ObjClass  # noqa: E402

_COLORS = {
    "person": (90, 220, 90),
    "vehicle": (255, 150, 60),
    "non_motor": (60, 190, 255),
}
_ZONE_COLORS = {
    "fence_band": (0, 190, 245),
    "side_a": (70, 190, 70),
    "side_b": (70, 70, 220),
}


def _draw_zones(frame, zones) -> None:
    h, w = frame.shape[:2]
    for zone in zones:
        points = np.array([
            [int(round(x * w)), int(round(y * h))]
            for x, y in zone.points], dtype=np.int32)
        color = _ZONE_COLORS.get(zone.zone_id, (180, 180, 180))
        cv2.polylines(frame, [points], True, color, 2)
        x, y = points[0]
        cv2.putText(frame, zone.zone_id, (x + 4, max(18, y - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)


def _draw_detections(frame, detections) -> None:
    h, w = frame.shape[:2]
    for det in detections:
        cls = det["class"]
        x, y, bw, bh = det["box"]
        x1 = max(0, min(w - 1, int(round(x * w))))
        y1 = max(0, min(h - 1, int(round(y * h))))
        x2 = max(x1 + 1, min(w, int(round((x + bw) * w))))
        y2 = max(y1 + 1, min(h, int(round((y + bh) * h))))
        color = _COLORS.get(cls, (230, 230, 230))
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        label = f"{cls} {float(det['confidence']):.2f}"
        (tw, th), _ = cv2.getTextSize(
            label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        lx = x1 if x1 + tw + 6 <= w else max(0, x2 - tw - 6)
        ty = max(y1, th + 5)
        cv2.rectangle(frame, (lx, ty - th - 5),
                      (min(w, lx + tw + 6), ty), color, -1)
        cv2.putText(frame, label, (lx + 3, ty - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (15, 20, 28), 1,
                    cv2.LINE_AA)


def _draw_hud(frame, t: float, detections: int, alert: str, fps: float) -> None:
    cv2.rectangle(frame, (0, 0), (560, 34), (15, 20, 28), -1)
    text = (f"video {fps:.0f} FPS | detection update ~1 FPS | "
            f"targets {detections} | t={t:05.2f}s")
    cv2.putText(frame, text, (10, 23), cv2.FONT_HERSHEY_SIMPLEX,
                0.5, (180, 225, 210), 1, cv2.LINE_AA)
    if alert:
        h, w = frame.shape[:2]
        cv2.rectangle(frame, (max(8, w - 360), 44), (w - 8, 82),
                      (20, 165, 245), -1)
        cv2.putText(frame, alert, (max(18, w - 350), 70),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (12, 18, 28), 1,
                    cv2.LINE_AA)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("report")
    ap.add_argument("output")
    ap.add_argument("--config", default=str(ROOT / "config" / "site.fence.yaml"))
    ap.add_argument("--hold-seconds", type=float, default=1.5,
                    help="检测框在下次检测前的最大保持时间")
    ap.add_argument("--event-hold-seconds", type=float, default=3.0)
    args = ap.parse_args()

    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    keyframes = sorted(report["frames"], key=lambda f: float(f["time_s"]))
    site = load_site(args.config)
    zones = site.scenarios[0].zones if site.scenarios else []

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        raise SystemExit(f"cannot open video: {args.video}")
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    encoder = subprocess.Popen([
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{width}x{height}", "-r", f"{fps:g}", "-i", "-",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output),
    ], stdin=subprocess.PIPE)

    key_index = 0
    latest_dets = []
    latest_time = -999.0
    alert_until = -1.0
    alert_text = ""
    frames_written = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            t = frames_written / fps
            while (key_index < len(keyframes)
                   and float(keyframes[key_index]["time_s"]) <= t + 1e-6):
                item = keyframes[key_index]
                latest_dets = list(item.get("detections") or [])
                latest_time = float(item["time_s"])
                for hit in item.get("hits") or []:
                    if hit.get("kind") == "event_new":
                        alert_text = "F02 FENCE WARNING"
                        alert_until = t + args.event_hold_seconds
                    elif hit.get("kind") == "event_escalate":
                        alert_text = "F02 FENCE CONFIRMED"
                        alert_until = t + args.event_hold_seconds
                key_index += 1
            visible = (latest_dets
                       if t - latest_time <= args.hold_seconds else [])
            _draw_zones(frame, zones)
            _draw_detections(frame, visible)
            _draw_hud(frame, t, len(visible),
                      alert_text if t <= alert_until else "", fps)
            assert encoder.stdin is not None
            encoder.stdin.write(frame.tobytes())
            frames_written += 1
    finally:
        cap.release()
        if encoder.stdin is not None:
            encoder.stdin.close()
        code = encoder.wait()

    if code != 0 or frames_written == 0:
        raise SystemExit(f"encoding failed: code={code}, frames={frames_written}")
    print(f"smooth video -> {output} ({frames_written} frames @ {fps:g} FPS)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
