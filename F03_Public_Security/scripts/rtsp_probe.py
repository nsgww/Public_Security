#!/usr/bin/env python3
"""RTSP 连通性自检：在开发板上探测编码/分辨率/帧率并解一帧。

用法:
    python3 scripts/rtsp_probe.py "rtsp://user:pass@192.168.1.100:554/stream"
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("uri")
    args = ap.parse_args()
    uri = args.uri

    print("[probe] ffprobe ...")
    t0 = time.perf_counter()
    run = subprocess.run([
        "ffprobe", "-v", "error", "-rtsp_transport", "tcp",
        "-timeout", "5000000",
        "-select_streams", "v:0", "-show_entries",
        "stream=codec_name,width,height,avg_frame_rate,r_frame_rate,bit_rate",
        "-of", "json", uri,
    ], capture_output=True, text=True, timeout=30)
    if run.returncode != 0:
        print("[probe] FAIL", run.stderr.strip()[-500:])
        return 1
    info = json.loads(run.stdout)["streams"][0]
    avg_fps = info.get("avg_frame_rate", "0/0")
    r_fps = info.get("r_frame_rate", "0/0")
    fps = r_fps if avg_fps in ("", "0/0") else avg_fps
    print(f"[probe] codec={info.get('codec_name')} "
          f"size={info.get('width')}x{info.get('height')} "
          f"fps={fps} "
          f"bitrate={info.get('bit_rate')} "
          f"probe={time.perf_counter() - t0:.1f}s")

    print("[probe] decode one frame ...")
    t1 = time.perf_counter()
    dec = subprocess.run([
        "ffmpeg", "-v", "error", "-rtsp_transport", "tcp",
        "-timeout", "5000000", "-i", uri,
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ], capture_output=True, timeout=30)
    size = len(dec.stdout)
    if dec.returncode != 0 or size <= 0:
        print("[probe] FAIL decode:", dec.stderr.decode(errors="replace")[-500:])
        return 1
    print(f"[probe] frame bytes={size} "
          f"decode={time.perf_counter() - t1:.1f}s")
    print("[probe] PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
