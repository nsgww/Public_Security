"""冒烟 10：F03 护学规则（过街需求 / 占用上报 / 疑似未让行 / 停车礼让）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.domain import Detection, ObjClass, Track  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402


def person_at(tid: int, x: float, y: float, ts: float) -> Track:
    det = Detection(cls=ObjClass.PERSON, conf=0.9, x=x - 0.01, y=y - 0.04,
                    w=0.02, h=0.04)
    trk = Track(track_id=tid, cls=ObjClass.PERSON, det=det, first_seen=ts, last_seen=ts)
    trk.trail.append((ts, x, y))
    return trk


def vehicle_at(tid: int, prev_x: float, x: float, y: float,
               ts: float, dt: float = 1.0) -> Track:
    det = Detection(cls=ObjClass.VEHICLE, conf=0.9, x=x - 0.03, y=y - 0.05,
                    w=0.06, h=0.05)
    trk = Track(track_id=tid, cls=ObjClass.VEHICLE, det=det, first_seen=ts - dt,
                last_seen=ts)
    trk.trail.extend([(ts - dt, prev_x, y), (ts, x, y)])
    return trk


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    f03 = next(s for s in site.scenarios if s.scenario == "F03")

    # 1) 候行 2 秒 → 过街需求；行人进入斑马线 → 占用上报
    rule = build_rule(f03)
    hits = []
    for ts in (0.0, 1.0, 2.1):
        hits.extend(rule.update(ts, [person_at(1, 0.20, 0.70, ts),
                                     person_at(2, 0.26, 0.72, ts)]))
    kinds = [h.kind for h in hits]
    assert "demand_on" in kinds, f"候行未产生过街需求: {kinds}"
    on = next(h for h in hits if h.kind == "demand_on")
    assert on.payload["junction_id"] == "jct-school"
    assert on.payload["req_type"] == "ped_cross"

    hits = rule.update(3.0, [person_at(1, 0.50, 0.40, 3.0),
                             person_at(2, 0.52, 0.45, 3.0)])
    kinds = [h.kind for h in hits]
    assert "occupancy" in kinds, f"未上报斑马线占用: {kinds}"
    occ = next(h for h in hits if h.kind == "occupancy")
    assert occ.payload["occupied"] is True and occ.payload["count"] == 2
    assert "demand_off" in kinds, f"候行清空未撤销需求: {kinds}"

    # 2) 行人占用斑马线时车辆越过停止线 → 疑似未让行事件
    rule2 = build_rule(f03)
    rule2.update(3.0, [person_at(1, 0.50, 0.40, 3.0)])
    hits2 = rule2.update(4.0, [person_at(1, 0.50, 0.40, 4.0),
                               vehicle_at(7, 0.90, 0.74, 0.70, 4.0)])
    yield_hits = [h for h in hits2 if h.kind == "event_new"]
    assert len(yield_hits) == 1, f"未产生未让行事件: {[h.kind for h in hits2]}"
    h = yield_hits[0]
    assert h.payload["key"] == "F03:yield:crossing-1:7"
    assert h.payload["candidate"] is True
    assert h.payload["reason"] == "ped_on_zebra"
    assert h.payload["quality"]["ped_on_zebra"] >= 1

    # 同一车辆重复越线只报一次
    more = rule2.update(4.2, [person_at(1, 0.50, 0.40, 4.2),
                              vehicle_at(7, 0.76, 0.72, 0.70, 4.2, dt=0.2)])
    assert not [x for x in more if x.kind == "event_new"], "同一车辆重复上报"

    # 3) 停车礼让（未越线）与低速蠕行（低于速度门限）均不产生事件
    rule3 = build_rule(f03)
    rule3.update(3.0, [person_at(1, 0.50, 0.40, 3.0)])
    stopped = rule3.update(4.0, [person_at(1, 0.50, 0.40, 4.0),
                                 vehicle_at(8, 0.86, 0.85, 0.70, 4.0)])
    assert not [x for x in stopped if x.kind == "event_new"], "停车礼让不应产生事件"
    creep = rule3.update(6.0, [person_at(1, 0.50, 0.40, 6.0),
                               vehicle_at(9, 0.790, 0.770, 0.70, 6.0, dt=2.0)])
    assert not [x for x in creep if x.kind == "event_new"], "低速蠕行不应产生事件"

    print("rules f03 ok")


if __name__ == "__main__":
    main()
