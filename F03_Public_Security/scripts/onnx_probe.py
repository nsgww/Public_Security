#!/usr/bin/env python3
"""Print ONNX input/output metadata without running a model."""
from __future__ import annotations

import sys

import onnxruntime as ort


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: onnx_probe.py MODEL.onnx")
        return 2
    session = ort.InferenceSession(
        sys.argv[1], providers=["CPUExecutionProvider"])
    meta = session.get_modelmeta().custom_metadata_map
    if meta:
        print("metadata:")
        for key, value in sorted(meta.items()):
            print(f"  {key}: {value}")
    print("inputs:")
    for item in session.get_inputs():
        print(f"  {item.name}: shape={item.shape} type={item.type}")
    print("outputs:")
    for item in session.get_outputs():
        print(f"  {item.name}: shape={item.shape} type={item.type}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
