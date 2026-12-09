#!/usr/bin/env python3
"""Verify RTMPose observations participate in F02 crossing decisions."""
from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "F02_Public_Security/src"))

from k3edge.config.models import ScenarioCfg, ZoneCfg
from k3edge.domain import Detection, ObjClass, PoseObservation, Severity, Track
from k3edge.rules.scenarios.f02_fence import F02FenceRule


def zone(zone_id: str, x1: float, x2: float, category: str) -> ZoneCfg:
    return ZoneCfg(
        zone_id, "polygon",
        [[x1, 0.1], [x2, 0.1], [x2, 0.95], [x1, 0.95]],
        {"category": category},
    )


def rule() -> F02FenceRule:
    return F02FenceRule(ScenarioCfg(
        "F02", "cam-f02", "test",
        [
            zone("a", 0.0, 0.45, "side_a"),
            zone("band", 0.45, 0.55, "fence_band"),
            zone("b", 0.55, 1.0, "side_b"),
        ],
        {
            "pose_required": True,
            "pose_keypoint_conf": 0.5,
            "pose_required_lower_body_points": 4,
        },
    ))


def track(x: float, ts: float) -> Track:
    det = Detection(ObjClass.PERSON, 0.9, x - 0.05, 0.2, 0.1, 0.6)
    return Track(7, ObjClass.PERSON, det, 0.0, ts, hits=3)


def crossing_pose(ts: float) -> PoseObservation:
    points = [[0.5, 0.5, 0.0] for _ in range(17)]
    for index, x in zip(range(11, 17), [0.40, 0.42, 0.58, 0.60, 0.41, 0.59]):
        points[index] = [x, 0.65 + (index - 11) * 0.02, 0.9]
    return PoseObservation(
        track_id=7, ts=ts, keypoints=points, score=0.9,
        model_version="rtmpose-test", inference_ms=12.0)


def check_strong_pose() -> None:
    detector = rule()
    assert detector.update(0.0, [track(0.3, 0.0)]) == []
    candidate = track(0.5, 1.0)
    assert detector.pose_candidates([candidate])[0].track_id == 7
    hits = detector.update(
        1.0, [candidate], {7: crossing_pose(1.0)})
    assert hits[0].kind == "event_new"
    hits = detector.update(
        2.0, [track(0.7, 2.0)], {7: crossing_pose(1.0)})
    hit = hits[0]
    assert hit.kind == "event_escalate"
    assert hit.severity is Severity.CRITICAL
    assert hit.payload["review_required"] is False
    assert hit.payload["pose_crossing_evidence"] is True


def check_pose_degradation() -> None:
    detector = rule()
    detector.update(0.0, [track(0.3, 0.0)])
    detector.update(1.0, [track(0.5, 1.0)])
    hit = detector.update(2.0, [track(0.7, 2.0)])[0]
    assert hit.severity is Severity.WARN
    assert hit.payload["review_required"] is True
    assert hit.payload["review_reason"] == "pose_unavailable"


if __name__ == "__main__":
    check_strong_pose()
    check_pose_degradation()
    print("PASS: F02 RTMPose crossing evidence and safe degradation")
