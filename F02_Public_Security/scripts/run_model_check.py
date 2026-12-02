#!/usr/bin/env python3
"""板端真实模型自检：YOLO 检测 + RTMPose 姿态 + Qwen3VL 复核。

用法（开发板上）:
    python3 scripts/run_model_check.py
    python3 scripts/run_model_check.py --video /usr/share/yolo-demo/1.mp4 --ts 5
    python3 scripts/run_model_check.py --no-vlm      # 跳过 VLM（省时间）
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.domain import ObjClass  # noqa: E402
from k3edge.perception import OnnxYoloDetector, RtmPoseEstimator  # noqa: E402


def grab_frame(video: str, ts: float) -> np.ndarray:
    meta = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=p=0", video,
    ]).decode().strip()
    w, h = [int(x) for x in meta.split(",")[:2]]
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-ss", str(ts), "-i", video,
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ])
    return np.frombuffer(raw[: w * h * 3], dtype=np.uint8).reshape(h, w, 3)


def frame_to_jpg(frame: np.ndarray, path: Path) -> Path:
    h, w = frame.shape[:2]
    ppm = path.with_suffix(".ppm")
    ppm.write_bytes(f"P6\n{w} {h}\n255\n".encode("ascii") + frame.tobytes())
    # 视觉端按 640 宽送图：整图不切片，视觉 token 数可控
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(ppm),
                    "-vf", "scale=640:-2", str(path)], check=True)
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "site.demo.yaml"))
    ap.add_argument("--video", default="/usr/share/yolo-demo/1.mp4")
    ap.add_argument("--ts", type=float, default=3.0)
    ap.add_argument("--no-vlm", action="store_true")
    ap.add_argument("--vlm-tokens", type=int, default=32)
    ap.add_argument("--vlm-timeout", type=int, default=900)
    args = ap.parse_args()

    site = load_site(args.config)
    models = dict(site.models)
    ok = True

    frame = grab_frame(args.video, args.ts)
    print(f"[check] frame {frame.shape[1]}x{frame.shape[0]} "
          f"from {args.video}@{args.ts}s")

    det_cfg = dict(models.get("detector", {}) or {})
    det = OnnxYoloDetector(
        str(det_cfg.get("path", "/var/lib/models/yolov8n.q.onnx")),
        input_size=int(det_cfg.get("input_size", 640)),
        conf=float(det_cfg.get("conf", 0.25)),
        iou=float(det_cfg.get("iou", 0.45)),
        threads=int(det_cfg.get("threads", 8)))
    t0 = time.perf_counter()
    dets = det.detect(frame)
    det_ms = (time.perf_counter() - t0) * 1000
    counts = {ObjClass.PERSON: 0, ObjClass.VEHICLE: 0, ObjClass.NON_MOTOR: 0}
    for d in dets:
        counts[d.cls] += 1
    print(f"[check] yolo {det_ms:.0f} ms detections={len(dets)} "
          f"person={counts[ObjClass.PERSON]} vehicle={counts[ObjClass.VEHICLE]} "
          f"non_motor={counts[ObjClass.NON_MOTOR]}")
    for d in dets[:5]:
        print(f"  {d.cls.value:9s} conf={d.conf:.2f} "
              f"box=({d.x:.2f},{d.y:.2f},{d.w:.2f},{d.h:.2f})")

    pose_cfg = dict(models.get("pose", {}) or {})
    pose = RtmPoseEstimator(
        str(pose_cfg.get("path", "/var/lib/models/rtmpose-t/end2end.onnx")),
        threads=int(pose_cfg.get("threads", 8)))
    person = None
    for d in dets:
        if d.cls is ObjClass.PERSON and (person is None or d.w * d.h > person.w * person.h):
            person = d
    target = person
    if target is None:
        print("[check] no person detected, pose runs on center crop")
        from k3edge.domain import Detection
        target = Detection(cls=ObjClass.PERSON, conf=1.0,
                           x=0.3, y=0.2, w=0.4, h=0.6)
    t1 = time.perf_counter()
    pose_res = pose.estimate(frame, target)
    pose_ms = (time.perf_counter() - t1) * 1000
    kps = pose_res.get("keypoints", [])
    print(f"[check] rtmpose {pose_ms:.0f} ms keypoints={len(kps)} "
          f"score={pose_res.get('score', 0):.3f}")
    if len(kps) != 17:
        ok = False

    if not args.no_vlm:
        vlm_cfg = dict(models.get("vlm", {}) or {})
        gguf = str(vlm_cfg.get("gguf", ""))
        mmproj = str(vlm_cfg.get("mmproj", ""))
        if not (Path(gguf).exists() and Path(mmproj).exists()):
            print("[check] vlm skipped: model file missing")
        else:
            jpg = frame_to_jpg(frame, Path("/tmp/k3_model_check.jpg"))
            cmd = [
                "llama-mtmd-cli", "-m", gguf, "--mmproj", mmproj,
                "--image", str(jpg),
                "-p", "用一句话描述画面中的场景与主要目标。",
                "-n", str(args.vlm_tokens), "-t", "8", "-tb", "8",
                "-c", "4096", "-b", "2048", "-ub", "512", "--temp", "0.2",
            ]
            t2 = time.perf_counter()
            try:
                run = subprocess.run(cmd, capture_output=True, text=True,
                                     timeout=args.vlm_timeout)
                vlm_s = time.perf_counter() - t2
                tail = "\n".join(run.stdout.strip().splitlines()[-6:])
                print(f"[check] vlm {vlm_s:.1f}s rc={run.returncode}")
                print(tail if tail else "(无输出)")
                if run.returncode != 0:
                    ok = False
                    print("\n".join(run.stderr.strip().splitlines()[-6:]))
            except subprocess.TimeoutExpired:
                ok = False
                print(f"[check] vlm timeout after {args.vlm_timeout}s")

    print("[check] RESULT", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
