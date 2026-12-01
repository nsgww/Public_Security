"""冒烟 06：F02 翻越规则（确认 / 开口过滤 / 放弃关闭 / 去重）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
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

    print("rules f02 ok")


if __name__ == "__main__":
    main()
