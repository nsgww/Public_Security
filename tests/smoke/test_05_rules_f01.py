"""冒烟 05：F01 聚集规则全序列（预警→升级→恢复）与抖动抑制。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.domain import Detection, ObjClass, Severity, Track  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402

FPS = 10


def make_person(tid: int, x: float, y: float, ts: float) -> Track:
    w, h = 0.02, 0.04
    det = Detection(cls=ObjClass.PERSON, conf=0.9, x=x - w / 2, y=y - h, w=w, h=h)
    trk = Track(track_id=tid, cls=ObjClass.PERSON, det=det, first_seen=ts, last_seen=ts)
    trk.trail.append((ts, x, y))
    return trk


def crowd(n: int, ts: float) -> list[Track]:
    return [make_person(i + 1, 0.25 + (i % 8) * 0.06, 0.50 + (i // 8) * 0.10, ts)
            for i in range(n)]


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    f01 = next(s for s in site.scenarios if s.scenario == "F01")
    rule = build_rule(f01)

    hits = []
    for step in range(0, 111):           # t = 0.0 .. 11.0
        ts = step / FPS
        if ts < 4.0:
            tracks = crowd(7, ts)        # ≥warn_n(6) 持续 → 应预警
        elif ts < 8.0:
            tracks = crowd(9, ts)        # ≥esc_n(9) 持续 → 应升级
        else:
            tracks = crowd(2, ts)        # <rec_n(3) 持续 → 应恢复
        hits.extend(rule.update(ts, tracks))

    kinds = [h.kind for h in hits]
    assert kinds == ["event_new", "event_escalate", "event_recover"], \
        f"状态序列错误: {kinds}"
    t_new, t_esc, t_rec = (h.ts for h in hits)
    assert abs(t_new - 2.0) < 0.11, f"预警触发过早/过晚: {t_new}"
    assert abs(t_esc - 6.0) < 0.11, f"升级触发异常: {t_esc}"
    assert abs(t_rec - 10.0) < 0.11, f"恢复触发异常: {t_rec}"
    assert all(h.payload["key"] == "F01:watch:人员聚集区" for h in hits), \
        f"关联键必须稳定: {[h.payload['key'] for h in hits]}"
    assert hits[0].severity is Severity.WARN
    assert hits[1].severity is Severity.CRITICAL
    assert hits[2].payload["peak"] == 9, f"峰值应 9，实际 {hits[2].payload['peak']}"

    # 抖动抑制：人数在门限附近来回抖动（6→5→6→5，每次持续 < warn_s=2）
    rule2 = build_rule(f01)
    jitter_hits = []
    for step in range(0, 80):            # 8 秒
        ts = step / FPS
        n = 6 if (step // 15) % 2 == 0 else 5   # 1.5s 一档交替
        jitter_hits.extend(rule2.update(ts, crowd(n, ts)))
    assert not jitter_hits, f"抖动不应触发事件: {[h.kind for h in jitter_hits]}"

    # 恢复后冷却：recover 后 cooldown_s=1 内再次聚集不触发
    rule3 = build_rule(f01)
    for step in range(0, 31):            # 0-3s 触发一轮预警
        rule3.update(step / FPS, crowd(7, step / FPS))
    rec_hits = []
    for step in range(31, 61):           # 3.1-6s 散场触发恢复
        rec_hits.extend(rule3.update(step / FPS, crowd(1, step / FPS)))
    assert any(h.kind == "event_recover" for h in rec_hits)
    cool_hits = []
    for step in range(61, 70):           # 恢复后 1 秒内立即又聚集
        cool_hits.extend(rule3.update(step / FPS, crowd(9, step / FPS)))
    assert not [h for h in cool_hits if h.kind == "event_new"], "冷却期内不应重新触发"

    # 区域外无人：连续超过恢复时间不产生任何事件，活动状态应已恢复
    rule4 = build_rule(f01)
    rule4.update(0.0, crowd(7, 0.0))
    for step in range(1, 61):
        rule4.update(step / FPS, crowd(7, step / FPS))
    assert rule4.core.phase.name != "IDLE"
    empty_hits = []
    for step in range(61, 500):
        ts = step / FPS
        empty_hits.extend(rule4.update(ts, []))
    assert [h.kind for h in empty_hits] == ["event_recover"], (
        f"无人区域只应产生一次恢复事件: {empty_hits}")
    assert rule4.core.phase.name == "IDLE", "无人区域应已完成恢复"

    print("rules f01 ok")


if __name__ == "__main__":
    main()
