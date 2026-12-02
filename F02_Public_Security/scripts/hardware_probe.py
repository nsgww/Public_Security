#!/usr/bin/env python3
"""Collect K3 acceleration and ONNX runtime evidence on the target board."""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "output" / "hardware-probe.json"


def read_first(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def collect_system() -> dict:
    try:
        import cv2
        cv2_version = cv2.__version__
    except Exception as exc:
        cv2_version = f"unavailable: {exc}"
    return {
        "machine": platform.machine(),
        "kernel": platform.release(),
        "platform": platform.platform(),
        "os_release": read_first("/etc/os-release").splitlines()[:4],
        "meminfo": read_first("/proc/meminfo").splitlines()[:3],
        "cpu_count": os.cpu_count(),
        "cv2": cv2_version,
        "devices_npu": [str(p.name) for p in Path("/dev").glob("*npu*")],
        "devices_accel": [str(p.name) for p in Path("/dev").glob("*accel*")],
    }


def runtime_snapshot(import_ep: bool) -> dict:
    import onnxruntime as ort

    result = {
        "version": ort.__version__,
        "providers_before_ep": ort.get_available_providers(),
    }
    if import_ep:
        try:
            import spacemit_ort
            result["spacemit_ep_module"] = str(Path(spacemit_ort.__file__))
            result["providers_after_ep"] = ort.get_available_providers()
            result["all_providers"] = ort.get_all_providers()
        except Exception as exc:
            result["spacemit_ep_error"] = f"{type(exc).__name__}: {exc}"
    return result


def session_info(path: Path, providers: list[str], threads: int) -> dict:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    session = ort.InferenceSession(
        str(path), sess_options=options, providers=providers)
    inputs = session.get_inputs()
    outputs = session.get_outputs()
    shape = [1, 3, 640, 640]
    if inputs and inputs[0].shape and all(
            isinstance(value, int) for value in inputs[0].shape[1:]):
        shape = [1] + [int(value) for value in inputs[0].shape[1:]]
    blob = np.random.rand(*shape).astype(np.float32)
    samples = []
    for _ in range(3):
        started = time.perf_counter()
        session.run(None, {inputs[0].name: blob})
        samples.append(round((time.perf_counter() - started) * 1000.0, 2))
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "requested_providers": providers,
        "active_providers": session.get_providers(),
        "input": {
            "name": inputs[0].name,
            "shape": list(inputs[0].shape),
            "type": inputs[0].type,
        },
        "outputs": [{
            "name": item.name,
            "shape": list(item.shape),
            "type": item.type,
        } for item in outputs],
        "inference_ms": samples,
        "best_fps": round(1000.0 / min(samples), 2) if samples else 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", action="append", default=[])
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--providers", default="SpaceMITExecutionProvider,CPUExecutionProvider")
    parser.add_argument("--no-ep", action="store_true")
    parser.add_argument("--json", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()

    models = [Path(item) for item in args.model]
    if not models:
        models = sorted((ROOT / "models").glob("*.onnx"))
        models += sorted((ROOT / "models" / "best").glob("*.onnx"))

    result = {
        "schema": "k3-hardware-probe-v1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "system": collect_system(),
        "runtime": runtime_snapshot(not args.no_ep),
        "provider_order": args.providers.split(","),
        "threads": args.threads,
        "models": [],
    }

    output_path = Path(args.json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    for path in models:
        if not path.exists():
            result["models"].append({"path": str(path), "error": "not_found"})
            output_path.write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
            print(f"[probe] missing {path}")
            continue
        print(f"[probe] testing {path}", flush=True)
        try:
            result["models"].append(session_info(
                path, result["provider_order"], args.threads))
        except Exception as exc:
            result["models"].append({
                "path": str(path),
                "error": f"{type(exc).__name__}: {exc}",
            })
        output_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(json.dumps(result["models"][-1], ensure_ascii=False), flush=True)

    print(f"[probe] report {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
