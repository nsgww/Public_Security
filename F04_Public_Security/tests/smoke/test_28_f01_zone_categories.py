"""Smoke 28: F01 watch/queue/exclude zone semantics are independently applied."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import ScenarioCfg, ZoneCfg  # noqa: E402
from k3edge.domain import Detection, ObjClass, Track  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402


def person(track_id: int, x: float, y: float, ts: float) -> Track:
    det = Detection(cls=ObjClass.PERSON, conf=0.9,
                    x=x - 0.01, y=y - 0.02, w=0.02, h=0.02)
    track = Track(track_id=track_id, cls=ObjClass.PERSON, det=det,
                  first_seen=ts, last_seen=ts)
    track.trail.append((ts, x, y))
    return track


def partial_overlap_person(track_id: int, ts: float) -> Track:
    det = Detection(
        cls=ObjClass.PERSON, conf=0.9,
        x=0.35, y=0.05, w=0.15, h=0.40)
    return Track(track_id=track_id, cls=ObjClass.PERSON, det=det,
                 first_seen=ts, last_seen=ts)


def main() -> None:
    cfg = ScenarioCfg(
        scenario="F01", camera_id="cam-test", rule_version="f01-zones-v1",
        zones=[
            ZoneCfg("监测区", "polygon", [[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]],
                    {"label": "监测区", "category": "watch"}),
            ZoneCfg("排队区", "polygon", [[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]],
                    {"label": "排队区", "category": "queue"}),
        ],
        params={"warn_n": 1, "warn_s": 0.2, "esc_n": 99, "esc_s": 1,
                "rec_n": 0, "rec_s": 1, "queue_warn_n": 1,
                "queue_warn_s": 0.2, "queue_esc_n": 99, "queue_esc_s": 1,
                "queue_rec_n": 0, "queue_rec_s": 1},
    )
    rule = build_rule(cfg)
    assert len(rule.watch) == 1 and len(rule.queue) == 1 and len(rule.excludes) == 0

    hits = []
    for step in range(9):
        ts = step / 10.0
        tracks = [person(1, 0.1, 0.5, ts), person(2, 0.7, 0.5, ts)]
        hits.extend(rule.update(ts, tracks))

    new_kinds = [hit.payload.get("zone_kind") for hit in hits
                 if hit.kind == "event_new"]
    assert new_kinds == ["watch", "queue"], new_kinds
    assert all(hit.payload["key"].startswith("F01:") for hit in hits)

    excluded_cfg = ScenarioCfg(
        scenario="F01", camera_id="cam-test", rule_version="f01-exclude-v1",
        zones=[ZoneCfg(
            "监测区", "polygon", [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
            {"label": "监测区", "category": "watch"}),
               ZoneCfg(
                   "排除区", "polygon", [[0.0, 0.0], [0.4, 0.0], [0.4, 0.4], [0.0, 0.4]],
                   {"label": "排除区", "category": "exclude", "exclude": True})],
        params={"warn_n": 1, "warn_s": 0.2, "esc_n": 99, "rec_n": 0, "rec_s": 1})
    excluded_rule = build_rule(excluded_cfg)
    exclude_hits = []
    for step in range(6):
        ts = step / 10.0
        exclude_hits.extend(excluded_rule.update(ts, [person(1, 0.1, 0.1, ts)]))
    assert not exclude_hits, "排除区内人员不应触发聚集"

    # The foot is outside, but a meaningful part of the person box overlaps.
    for step in range(6):
        ts = 1.0 + step / 10.0
        exclude_hits.extend(
            excluded_rule.update(ts, [partial_overlap_person(2, ts)]))
    assert not exclude_hits, "检测框与排除区明显重叠时不应计入聚集"
    print("f01 zone categories ok")


if __name__ == "__main__":
    main()
