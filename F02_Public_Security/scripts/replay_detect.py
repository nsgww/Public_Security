#!/usr/bin/env python3
"""Run one recorded video through YOLO and F02, then save annotated evidence."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api.preview import encode_preview  # noqa: E402
from k3edge.app import build_detector  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.domain import Detection, ObjClass  # noqa: E402
from k3edge.ingestion.file_replay import FileReplaySource  # noqa: E402
from k3edge.perception import BlobDetector, CentroidTracker, OnnxYoloDetector, annotate_detections  # noqa: E402
from k3edge.rules.geometry import point_in_polygon  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402


def _draw_zones(image: np.ndarray, zones) -> np.ndarray:
    """Draw configured polygons so the reviewer can see the rule boundaries."""
    try:
        import cv2
    except ImportError:
        return image
    canvas = cv2.cvtColor(np.asarray(image, dtype=np.uint8),
                          cv2.COLOR_RGB2BGR)
    h, w = canvas.shape[:2]
    colors = {"fence_band": (0, 190, 255), "side_a": (70, 180, 70),
              "side_b": (70, 70, 230)}
    for zone in zones:
        points = np.array([
            [int(round(x * w)), int(round(y * h))]
            for x, y in zone.points], dtype=np.int32)
        color = colors.get(zone.zone_id, (180, 180, 180))
        cv2.polylines(canvas, [points], True, color, 2)
        x, y = points[0]
        cv2.putText(canvas, zone.zone_id, (x + 4, max(18, y - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    return cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)


def _draw_event_hits(image: np.ndarray, hits: list[dict]) -> np.ndarray:
    if not hits:
        return image
    try:
        import cv2
    except ImportError:
        return image
    canvas = cv2.cvtColor(np.asarray(image, dtype=np.uint8),
                          cv2.COLOR_RGB2BGR)
    h, w = canvas.shape[:2]
    is_confirmed = any(hit["kind"] == "event_escalate" for hit in hits)
    label = "F02 FENCE CONFIRMED" if is_confirmed else "F02 FENCE WARNING"
    color = (45, 45, 220) if is_confirmed else (30, 175, 245)
    x1, y1 = max(8, w - 255), 44
    cv2.rectangle(canvas, (x1, y1), (w - 8, y1 + 32), color, -1)
    cv2.putText(canvas, label, (x1 + 8, y1 + 22),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (12, 18, 28), 1,
                cv2.LINE_AA)
    return cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)


def _location(track, scenario) -> str:
    foot = track.det.foot
    for zone in scenario.zones:
        if zone.attrs.get("opening", False) and point_in_polygon(
                foot, zone.points):
            return "opening"
    for zone_id in ("fence_band", "side_a", "side_b"):
        zone = scenario.zone(zone_id)
        if zone and point_in_polygon(foot, zone.points):
            return zone_id
    return "out"


def _detection_dict(det: Detection) -> dict:
    return {
        "class": det.cls.value,
        "confidence": round(det.conf, 4),
        "box": [round(det.x, 5), round(det.y, 5),
                round(det.w, 5), round(det.h, 5)],
    }


def _write_image(path: Path, image: np.ndarray) -> None:
    try:
        import cv2
        if cv2.imwrite(str(path), cv2.cvtColor(image, cv2.COLOR_RGB2BGR)):
            return
    except ImportError:
        pass
    content_type, payload = encode_preview(image)
    if content_type == "image/jpeg":
        path.write_bytes(payload)
    else:
        path.write_bytes(payload)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "site.fence.yaml"))
    ap.add_argument("--video", default="", help="覆盖配置中的视频路径")
    ap.add_argument("--output", default=str(ROOT / "output" / "fence-replay"))
    ap.add_argument("--detector", choices=["auto", "blob", "onnx"], default="onnx")
    ap.add_argument("--max-frames", type=int, default=0)
    ap.add_argument("--tracker-distance", type=float, default=0.15,
                    help="低帧率回放时放宽的轨迹关联距离")
    ap.add_argument("--min-hits", type=int, default=2,
                    help="轨迹确认所需命中数")
    args = ap.parse_args()

    site = load_site(args.config)
    if len(site.cameras) != 1:
        ap.error("检测回放配置必须恰好包含一路摄像机")
    cam = site.cameras[0]
    if args.video:
        cam.uri = args.video
    cam.source = "file"

    if args.detector == "blob":
        detector = BlobDetector()
    else:
        m = dict(site.models.get("detector", {}) or {})
        detector = (OnnxYoloDetector(
            str(m.get("path", "/var/lib/models/yolov8n.q.onnx")),
            input_size=int(m.get("input_size", 640)),
            conf=float(m.get("conf", 0.20)),
            iou=float(m.get("iou", 0.45)),
            threads=int(m.get("threads", 8)))
            if args.detector == "onnx" else build_detector(site))

    source = FileReplaySource(
        cam.camera_id, cam.uri, width=cam.width, height=cam.height,
        fps=cam.fps, loop=False)
    tracker = CentroidTracker(
        max_dist=max(0.01, args.tracker_distance),
        min_hits=max(1, args.min_hits))
    scenario_rules = [(sc, build_rule(sc)) for sc in site.scenarios]
    out_dir = Path(args.output)
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    report = {
        "video": cam.uri,
        "site_id": site.site_id,
        "model": detector.model_version,
        "input_fps": cam.fps,
        "tracker": {"max_dist": max(0.01, args.tracker_distance),
                    "min_hits": max(1, args.min_hits)},
        "frames": [],
        "rule_hits": [],
    }
    frame_no = 0
    started = time.monotonic()
    source.open()
    try:
        while True:
            frame = source.read()
            if frame is None:
                break
            if args.max_frames and frame_no >= args.max_frames:
                break
            t0 = time.perf_counter()
            detections = detector.detect(frame.image)
            inference_ms = (time.perf_counter() - t0) * 1000.0
            tracks = tracker.update(frame.ts, detections)

            track_rows = []
            for track in tracks:
                track_rows.append({
                    "track_id": track.track_id,
                    "class": track.cls.value,
                    "foot": [round(track.det.foot[0], 4),
                             round(track.det.foot[1], 4)],
                    "zone": (_location(track, scenario_rules[0][0])
                             if scenario_rules else "out"),
                })
            frame_hits = []
            for scenario, rule in scenario_rules:
                for hit in rule.update(frame.ts, tracks):
                    hit_row = {
                        "scene": scenario.scenario,
                        "kind": hit.kind,
                        "severity": hit.severity.value,
                        "payload": dict(hit.payload),
                        "time_s": round(frame.mono, 3),
                    }
                    frame_hits.append(hit_row)
                    report["rule_hits"].append(hit_row)

            annotated = annotate_detections(
                frame.image, detections, inference_ms)
            if scenario_rules:
                annotated = _draw_zones(
                    annotated, scenario_rules[0][0].zones)
            annotated = _draw_event_hits(annotated, frame_hits)
            image_path = frames_dir / f"frame_{frame_no + 1:04d}.jpg"
            _write_image(image_path, annotated)
            report["frames"].append({
                "frame": frame_no + 1,
                "time_s": round(frame.mono, 3),
                "inference_ms": round(inference_ms, 1),
                "detections": [_detection_dict(d) for d in detections],
                "tracks": track_rows,
                "hits": frame_hits,
                "image": str(image_path),
            })
            print(
                f"[replay] frame={frame_no + 1} t={frame.mono:.2f}s "
                f"targets={len(detections)} hits={len(frame_hits)}",
                flush=True)
            frame_no += 1
    finally:
        source.close()

    report["elapsed_s"] = round(time.monotonic() - started, 3)
    report["processed_frames"] = frame_no
    report["event_count"] = len(report["rule_hits"])
    report["event_kinds"] = sorted({h["kind"] for h in report["rule_hits"]})
    report_path = out_dir / "report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    contact_path = out_dir / "contact.jpg"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-framerate", str(cam.fps),
        "-i", str(frames_dir / "frame_%04d.jpg"),
        "-vf", "scale=320:180,tile=3x3", "-frames:v", "1",
        str(contact_path),
    ], check=False)
    video_path = out_dir / "annotated.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-framerate", str(cam.fps),
        "-i", str(frames_dir / "frame_%04d.jpg"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(video_path),
    ], check=False)
    print(json.dumps({
        "processed_frames": frame_no,
        "event_count": report["event_count"],
        "event_kinds": report["event_kinds"],
        "report": str(report_path),
        "contact": str(contact_path),
        "annotated_video": str(video_path),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
