#!/usr/bin/env python3
"""Measure frame rate, payload size and server-side age of the MJPEG preview."""
from __future__ import annotations

import argparse
import statistics
import time
import urllib.request


def _header(block: bytes, name: bytes) -> str:
    for line in block.split(b"\r\n"):
        if line.lower().startswith(name.lower() + b":"):
            return line.split(b":", 1)[1].strip().decode("ascii", "replace")
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "url",
        nargs="?",
        default=(
            "http://127.0.0.1:18083/api/preview/stream"
            "?camera_id=cam-rtsp-01&token=demo-duty-token"))
    ap.add_argument("--seconds", type=float, default=6.0)
    args = ap.parse_args()

    started = time.monotonic()
    deadline = started + max(1.0, args.seconds)
    arrivals: list[float] = []
    sizes: list[int] = []
    ages: list[float] = []
    buffer = bytearray()
    seqs: list[int] = []

    with urllib.request.urlopen(args.url, timeout=10) as resp:
        if not resp.headers.get("Content-Type", "").startswith(
                "multipart/x-mixed-replace"):
            print("FAIL: not an MJPEG response")
            return 1
        while time.monotonic() < deadline:
            chunk = resp.read1(65536)
            if not chunk:
                break
            buffer.extend(chunk)
            while True:
                head = buffer.find(b"--frame\r\n")
                if head < 0:
                    if len(buffer) > 4096:
                        del buffer[:-4]
                    break
                if head:
                    del buffer[:head]
                split = buffer.find(b"\r\n\r\n")
                if split < 0:
                    break
                headers = bytes(buffer[2:split])
                try:
                    size = int(_header(headers, b"Content-Length"))
                except ValueError:
                    del buffer[:split + 4]
                    continue
                end = split + 4 + size + 2
                if len(buffer) < end:
                    break
                now = time.monotonic()
                arrivals.append(now)
                sizes.append(size)
                age = _header(headers, b"X-Frame-Age-Ms")
                if age:
                    ages.append(float(age))
                seq = _header(headers, b"X-Frame-Seq")
                if seq:
                    seqs.append(int(seq))
                del buffer[:end]

    if len(arrivals) < 2:
        print(f"FAIL: frames={len(arrivals)}")
        return 1
    span = arrivals[-1] - arrivals[0]
    fps = (len(arrivals) - 1) / span if span > 0 else 0.0
    unique = max(0, len(set(seqs)))
    print(
        f"frames={len(arrivals)} unique={unique} fps={fps:.1f} "
        f"avg_kb={statistics.mean(sizes) / 1024:.1f} "
        f"age_ms_median={statistics.median(ages):.1f} "
        f"age_ms_max={max(ages):.1f}"
        if ages else
        f"frames={len(arrivals)} unique={unique} fps={fps:.1f} "
        f"avg_kb={statistics.mean(sizes) / 1024:.1f}")
    return 0 if fps >= 4.0 and unique >= 4 else 1


if __name__ == "__main__":
    raise SystemExit(main())
