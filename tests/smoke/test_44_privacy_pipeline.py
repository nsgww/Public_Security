#!/usr/bin/env python3
"""跨 F01-F03 验证快照和事件录像的隐私处理管线。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F02_Public_Security", "F03_Public_Security")

CHECK = r"""
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from k3edge.domain import Detection, Frame, ObjClass, Severity
from k3edge.events.main_stream import DualStreamClipRecorder
from k3edge.events.manager import EventManager
from k3edge.events.privacy import protect_people, protect_privacy
from k3edge.events.store import EventStore
from k3edge.rules.engine import RuleHit

project = os.environ["PRIVACY_TEST_PROJECT"]
scenario = project[:3]
grid = np.indices((72, 96)).sum(axis=0).astype(np.uint8)
image = np.repeat(grid[..., None], 3, axis=2)
original = image.copy()
detections = [
    Detection(ObjClass.PERSON, 0.9, 0.1, 0.1, 0.25, 0.7),
    SimpleNamespace(cls=ObjClass.VEHICLE, box=(-8, 30, 94, 80)),
    SimpleNamespace(cls=ObjClass.NON_MOTOR, box=(200, 200, 220, 220)),
    SimpleNamespace(cls="unknown", box=(0, 0, 96, 72)),
]

strict, regions = protect_privacy(image, detections, policy="strict")
assert np.array_equal(image, original), "推理帧被修改"
assert [item["kind"] for item in regions] == ["person", "vehicle"], regions
assert regions[1]["box"] == [0, 30, 94, 72], regions
assert not np.array_equal(strict, original)

balanced, balanced_regions = protect_privacy(
    image, detections, policy="balanced")
assert np.array_equal(image, original)
assert balanced_regions[0]["box"][3] < regions[0]["box"][3]
assert balanced_regions[1]["box"][1] > regions[1]["box"][1]
legacy, legacy_boxes = protect_people(image, detections)
assert np.array_equal(image, original) and len(legacy_boxes) == 1

with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    store = EventStore(str(root / "events.db"))
    manager = EventManager(store, str(root / "evidence"), "site")
    frame = Frame(
        seq=1, ts=1_700_000_000.0, mono=1.0, image=image,
        source_id="cam", width=96, height=72)
    event = manager.on_hit(
        RuleHit("event_new", frame.ts, Severity.WARN, {
            "key": scenario + ":privacy", "zone_id": "z1", "count": 2,
        }),
        camera_id="cam", scenario=scenario, rule_version="r1",
        model_version="m1", frame=frame, detections=detections)
    assert event is not None
    privacy = event.detail["privacy"]
    assert privacy["applied"] is True and privacy["policy"] == "strict"
    assert {item["kind"] for item in privacy["regions"]} == {
        "person", "vehicle"}
    snapshot = next(
        item for item in event.detail["evidence"]
        if item["kind"] == "snapshot")
    assert snapshot["privacy_processed"] is True
    assert snapshot["privacy_applied"] is True
    payload = Path(snapshot["path"]).read_bytes()
    raster = payload.split(b"\n", 3)[3]
    saved = np.frombuffer(raster, dtype=np.uint8).reshape(image.shape)
    assert not np.array_equal(saved, image)
    assert np.array_equal(image, original), "manager 修改了推理帧"

    no_region = manager.on_hit(
        RuleHit("event_new", frame.ts + 1, Severity.WARN, {
            "key": scenario + ":no-region", "zone_id": "z2", "count": 0,
        }),
        camera_id="cam", scenario=scenario, rule_version="r1",
        model_version="m1", frame=frame, detections=[])
    no_region_snapshot = next(
        item for item in no_region.detail["evidence"]
        if item["kind"] == "snapshot")
    assert no_region_snapshot["privacy_processed"] is True
    assert no_region_snapshot["privacy_applied"] is False

    class Fallback:
        def __init__(self):
            self.calls = []
            self.closed = False

        def submit(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            return True

        def close(self):
            self.closed = True

    class RoutePart:
        def __init__(self):
            self.closed = False

        def status(self):
            return {"running": True}

        def close(self):
            self.closed = True

    fallback = Fallback()
    dual = DualStreamClipRecorder(
        str(root / "clips"), fallback=fallback, pre_s=0, post_s=0,
        privacy_evidence=True)
    recorder, assembler = RoutePart(), RoutePart()
    dual._routes["cam"] = (recorder, assembler, None)
    assert dual.status("cam")["evidence_route"] == "fallback"
    assert dual.submit("cam", "event", "new", 10.0, trigger_ts=123.0)
    assert len(fallback.calls) == 1
    assert recorder.status()["running"], "主码流连续录像被停止"
    dual.close()
    assert recorder.closed and assembler.closed and fallback.closed
    store.close()
"""


def main() -> None:
    for project in PROJECTS:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / project / "src")
        env["PRIVACY_TEST_PROJECT"] = project
        subprocess.run(
            [sys.executable, "-c", CHECK],
            cwd=str(ROOT / project), env=env, check=True, timeout=30)
    print("PASS: privacy pipeline in F01-F03")


if __name__ == "__main__":
    main()
