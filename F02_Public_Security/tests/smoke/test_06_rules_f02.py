"""冒烟 06：F02 翻越规则（确认 / 开口过滤 / 放弃关闭 / 去重）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.config.models import ScenarioCfg, ZoneCfg  # noqa: E402
from k3edge.domain import Detection, ObjClass, Track  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402


def person_at(tid: int, x: float, y: float, ts: float) -> Track:
    w, h = 0.02, 0.04
    det = Detection(cls=ObjClass.PERSON, conf=0.9, x=x - w / 2, y=y - h, w=w, h=h)
    trk = Track(track_id=tid, cls=ObjClass.PERSON, det=det, first_seen=ts, last_seen=ts)
    trk.trail.append((ts, x, y))
    return trk


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    f02 = next(s for s in site.scenarios if s.scenario == "F02")

    # 1) 确认翻越：A 侧 → 护栏带(疑似) → B 侧(确认)
    rule = build_rule(f02)
    seq = [(0.30, 0.50), (0.50, 0.50), (0.70, 0.50)]
    hits = []
    for i, (x, y) in enumerate(seq):
        hits.extend(rule.update(i * 1.0, [person_at(1, x, y, i * 1.0)]))
    kinds = [h.kind for h in hits]
    assert kinds == ["event_new", "event_escalate"], f"翻越序列错误: {kinds}"
    assert hits[0].payload["candidate"] is True
    assert hits[1].payload["candidate"] is False
    assert hits[0].payload["key"] == hits[1].payload["key"] == "F02:1"
    assert hits[1].payload["direction"] == "a_to_b"

    # 反方向：B 侧 → 护栏带 → A 侧，同样生成疑似并确认。
    reverse = build_rule(f02)
    reverse_hits = []
    for i, (x, y) in enumerate([(0.70, 0.50), (0.50, 0.50), (0.30, 0.50)]):
        reverse_hits.extend(
            reverse.update(i, [person_at(11, x, y, float(i))]))
    assert [hit.kind for hit in reverse_hits] == [
        "event_new", "event_escalate"]
    assert reverse_hits[-1].payload["direction"] == "b_to_a"

    # 2) 合法开口穿行：全程无事件
    rule2 = build_rule(f02)
    hits2 = []
    for i, (x, y) in enumerate([(0.30, 0.08), (0.50, 0.08), (0.70, 0.08)]):
        hits2.extend(rule2.update(i * 1.0, [person_at(2, x, y, i * 1.0)]))
    assert hits2 == [], f"开口穿行不应产生事件: {[h.kind for h in hits2]}"

    # 3) 入带折返：疑似 → 放弃关闭；同一轨迹再去重（不再产生 event_new）
    rule3 = build_rule(f02)
    hits3 = []
    path = [(0.30, 0.50), (0.50, 0.60), (0.30, 0.60)]
    for i, (x, y) in enumerate(path):
        hits3.extend(rule3.update(i * 1.0, [person_at(3, x, y, i * 1.0)]))
    kinds3 = [h.kind for h in hits3]
    assert kinds3 == ["event_new", "event_close"], f"折返序列错误: {kinds3}"
    assert hits3[1].payload["reason"] == "aborted"
    again = []
    for j, (x, y) in enumerate([(0.30, 0.50), (0.50, 0.60)]):
        again.extend(rule3.update(3.0 + j, [person_at(3, x, y, 3.0 + j)]))
    assert not [h for h in again if h.kind == "event_new"], "同一轨迹重复进带不应再报疑似"
    duplicate_exit = rule3.update(
        5.0, [person_at(3, 0.70, 0.50, 5.0)])
    assert not [h for h in duplicate_exit
                if h.kind in ("event_escalate", "event_close")]

    # 护栏带内轨迹丢失：保留原事件并升级为待复核，不能悬挂为普通疑似。
    lost_rule = build_rule(f02)
    lost_rule.update(0.0, [person_at(12, 0.30, 0.50, 0.0)])
    candidate = lost_rule.update(
        1.0, [person_at(12, 0.50, 0.50, 1.0)])
    lost = lost_rule.update(2.0, [])
    assert [hit.kind for hit in candidate] == ["event_new"]
    assert len(lost) == 1 and lost[0].kind == "event_escalate", lost
    assert lost[0].payload["review_required"] is True
    assert lost[0].payload["review_reason"] == "track_lost_during_crossing"
    assert lost[0].payload["key"] == candidate[0].payload["key"]

    # 短时 coast 保留原轨迹状态，恢复时将不完整证据送待复核。
    grace_cfg = ScenarioCfg(
        scenario="F02", camera_id="cam", rule_version="test",
        zones=f02.zones, params={"occlusion_grace_s": 0.8})
    grace_rule = build_rule(grace_cfg)
    grace_rule.update(0.0, [person_at(20, 0.30, 0.50, 0.0)])
    grace_rule.update(1.0, [person_at(20, 0.50, 0.50, 1.0)])
    coast = person_at(20, 0.50, 0.50, 1.0)
    coast.coast = 1
    assert grace_rule.update(1.2, [coast]) == []
    recovered = grace_rule.update(
        1.4, [person_at(20, 0.70, 0.50, 1.4)])
    assert len(recovered) == 1 and recovered[0].kind == "event_escalate"
    assert recovered[0].payload["review_required"] is True
    assert recovered[0].payload["review_reason"] == "occluded_exit"

    # 护栏带持续滞留超时后，疑似事件升级为待复核。
    timeout_cfg = ScenarioCfg(
        scenario="F02", camera_id="cam", rule_version="test",
        zones=f02.zones, params={"band_timeout_s": 2.0})
    timeout_rule = build_rule(timeout_cfg)
    timeout_rule.update(0.0, [person_at(21, 0.30, 0.50, 0.0)])
    timeout_rule.update(1.0, [person_at(21, 0.50, 0.50, 1.0)])
    timeout_hits = timeout_rule.update(
        3.0, [person_at(21, 0.50, 0.50, 3.0)])
    assert len(timeout_hits) == 1
    assert timeout_hits[0].payload["review_reason"] == "band_dwell_timeout"
    assert timeout_hits[0].payload["key"] == "F02:21"

    # 多护栏段各自关联轨迹：同一时刻两人分别跨越两个段，事件键不能冲突。
    def rect(zone_id, category, segment, x1, x2, y1, y2):
        return ZoneCfg(
            zone_id, "polygon",
            [[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
            {"category": category, "segment_id": segment})

    multi_cfg = ScenarioCfg(
        scenario="F02", camera_id="cam", rule_version="test",
        zones=[
            rect("north-a", "side_a", "north", 0.0, 0.45, 0.1, 0.4),
            rect("north-band", "fence_band", "north", 0.45, 0.55, 0.1, 0.4),
            rect("north-b", "side_b", "north", 0.55, 1.0, 0.1, 0.4),
            rect("south-a", "side_a", "south", 0.0, 0.45, 0.6, 0.9),
            rect("south-band", "fence_band", "south", 0.45, 0.55, 0.6, 0.9),
            rect("south-b", "side_b", "south", 0.55, 1.0, 0.6, 0.9),
        ])
    multi_rule = build_rule(multi_cfg)
    multi_hits = []
    for ts, first_x, second_x in (
            (0.0, 0.30, 0.30), (1.0, 0.50, 0.50),
            (2.0, 0.70, 0.70)):
        multi_hits.extend(multi_rule.update(ts, [
            person_at(31, first_x, 0.25, ts),
            person_at(32, second_x, 0.75, ts),
        ]))
    assert [hit.kind for hit in multi_hits] == [
        "event_new", "event_new", "event_escalate", "event_escalate"]
    assert {hit.payload["key"] for hit in multi_hits} == {
        "F02:north:31", "F02:south:32"}

    # 去重窗口内抑制重复候选，窗口到期后允许同一轨迹再次生成事件。
    dedupe_cfg = ScenarioCfg(
        scenario="F02", camera_id="cam", rule_version="test",
        zones=f02.zones, params={"dedupe_window_s": 5.0})
    dedupe_rule = build_rule(dedupe_cfg)
    dedupe_hits = []
    for ts, x in enumerate((0.30, 0.50, 0.30, 0.30, 0.50, 0.70)):
        dedupe_hits.extend(
            dedupe_rule.update(float(ts), [person_at(40, x, 0.50, float(ts))]))
    assert [hit.kind for hit in dedupe_hits].count("event_new") == 1
    dedupe_rule.update(8.0, [person_at(40, 0.30, 0.50, 8.0)])
    after_window = dedupe_rule.update(
        9.0, [person_at(40, 0.50, 0.50, 9.0)])
    assert [hit.kind for hit in after_window] == ["event_new"]

    print("rules f02 ok")


if __name__ == "__main__":
    main()
