"""Benchmark the continuous display decoder on a board."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.ingestion.continuous import ContinuousVideoSource  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("video")
    parser.add_argument("--fps", type=float, default=15.0)
    parser.add_argument("--max-height", type=int, default=1080)
    parser.add_argument("--seconds", type=float, default=5.0)
    args = parser.parse_args()

    samples: list[tuple[float, tuple[int, ...]]] = []
    source = ContinuousVideoSource(
        "benchmark", args.video, fps=args.fps,
        max_height=args.max_height)
    source.set_frame_sink(
        lambda image: samples.append((time.monotonic(), image.shape)))
    source.start()
    try:
        time.sleep(max(1.0, args.seconds))
        status = source.status()
    finally:
        source.stop()

    span = samples[-1][0] - samples[0][0] if len(samples) > 1 else 0.0
    print(json.dumps({
        "status": status,
        "samples": len(samples),
        "shape": samples[-1][1] if samples else None,
        "span_s": round(span, 3),
        "measured_fps": round((len(samples) - 1) / span, 2)
        if span > 0 else 0.0,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
