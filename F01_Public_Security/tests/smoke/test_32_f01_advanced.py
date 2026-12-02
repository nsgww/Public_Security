"""Smoke 32: F01 multi-zone, active window, quality, privacy and freeze."""
from __future__ import annotations

from datetime import datetime
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.app import FreezeDetector  # noqa: E402
from k3edge.config import ScenarioCfg, ZoneCfg  # noqa: E402
from k3edge.domain import Detection, ObjClass, Track  # noqa: E402
from k3edge.events.privacy import protect_people  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402


def person(track_id: int, x: float, conf: float, ts: float) -> Track:
    det = Detection(cls=ObjClass.PERSON, conf=conf, x=x - 0.01,
                    y=0.48, w=0.02, h=0.02)
    return Track(track_id=track_id, cls=ObjClass.PERSON, det=det,
                 first_seen=ts, last_seen=ts)


def main() -> None:
    cfg = ScenarioCfg(
        scenario="F01", camera_id="cam-test", rule_version="f01-advanced-v1",
        zones=[
            ZoneCfg("东区", "polygon",
                    [[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]],
                    {"category": "watch", "area_m2": 100}),
            ZoneCfg("西区", "polygon",
                    [[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]],
                    {"category": "watch", "area_m2": 100}),
        ],
        params={
            "warn_n": 1, "warn_s": 0.2, "esc_n": 99, "esc_s": 99,
            "rec_n": 0, "rec_s": 1, "active_windows": ["09:00-11:00"],
            "low_conf_threshold": 0.5,
        },
    )
    rule = build_rule(cfg)
    base = datetime(
        2026, 12, 2, 10, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    hits = []
    for step in range(4):
        ts = base + step * 0.1
        hits.extend(rule.update(
            ts, [person(1, 0.2, 0.3, ts), person(2, 0.7, 0.9, ts)]))
    new_hits = [hit for hit in hits if hit.kind == "event_new"]
    assert {hit.payload["key"] for hit in new_hits} == {
        "F01:watch:东区", "F01:watch:西区"}
    first = new_hits[0].payload
    assert first["density_per_m2"] == 0.01
    assert first["quality"]["low_confidence"] is True
    assert first["quality"]["low_confidence_count"] == 1
    assert first["quality"]["small_person_count"] == 1
    assert "low_detection_confidence" in first["quality"][
        "low_confidence_reasons"]

    overlap_rule = build_rule(ScenarioCfg(
        scenario="F01", camera_id="cam-overlap", rule_version="test",
        zones=[ZoneCfg("z", "polygon",
                       [[0, 0], [1, 0], [1, 1], [0, 1]],
                       {"category": "watch"})],
        params={
            "warn_n": 2, "warn_s": 0, "esc_n": 99, "esc_s": 99,
            "rec_n": 0, "rec_s": 1, "low_conf_threshold": 0.35,
            "min_person_height_ratio": 0.05,
            "occlusion_overlap_threshold": 0.5,
        },
    ))
    overlap_hits = overlap_rule.update(
        base, [person(11, 0.25, 0.9, base), person(12, 0.255, 0.9, base)])
    quality = next(hit.payload["quality"] for hit in overlap_hits
                   if hit.kind == "event_new")
    assert quality["small_person_count"] == 2
    assert quality["occlusion_overlap_pairs"] == 1
    assert "overlap_occlusion_heuristic" in quality[
        "low_confidence_reasons"]

    outside = base + 5 * 3600
    assert not rule.update(
        outside, [person(3, 0.2, 0.9, outside), person(4, 0.7, 0.9, outside)])

    image = np.random.default_rng(7).integers(
        0, 255, (40, 40, 3), dtype=np.uint8)
    detection = Detection(ObjClass.PERSON, 0.9, 0.1, 0.1, 0.2, 0.4)
    protected, regions = protect_people(image, [detection], min_box_px=2)
    assert regions and not np.array_equal(protected[:8, 5:11], image[:8, 5:11])
    assert np.array_equal(protected[30:, :], image[30:, :])

    freeze = FreezeDetector(diff_threshold=0.1, freeze_seconds=5)
    still = np.zeros((64, 64, 3), dtype=np.uint8)
    freeze.update(still)
    freeze.update(still)
    freeze._same_since -= 6
    assert freeze.update(still) is True
    moving = np.random.default_rng(1).integers(
        0, 255, (64, 64, 3), dtype=np.uint8)
    assert freeze.update(moving) is False
    print("f01 advanced ok")


if __name__ == "__main__":
    main()
