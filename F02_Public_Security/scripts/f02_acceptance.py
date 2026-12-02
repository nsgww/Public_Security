#!/usr/bin/env python3
"""F02 翻越护栏验收统计：样本清单 × 事件库 → TP/FP/FN/无法判定 + 误报率 + 录像覆盖率。

用法：
    python scripts/f02_acceptance.py --db data/events.db \
        --manifest samples.json --site-id f02-fence --hours 8.0

manifest JSON 格式（授权回放/封闭场地演练的标注清单）：
[
  {"label": "positive", "camera_id": "cam-f02",
   "start": "2026-12-01T10:00:00", "end": "2026-12-01T10:00:30"},
  {"label": "hard_negative", ...}
]
label ∈ positive（正例，应检出确认）/ hard_negative（难负例，不应上报）。
统计口径（需求 §10.3）：按点位 + 锁定时间窗匹配，重复上报计为额外误报。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.events import EventStore  # noqa: E402


def _overlap(a_start: str, a_end: str, b_start: str, b_end: str) -> bool:
    return a_start <= b_end and b_start <= a_end


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/events.db")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--site-id", default="")
    ap.add_argument("--hours", type=float, required=True,
                    help="自然负样本累计路小时（误报率分母）")
    args = ap.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    store = EventStore(args.db)
    events, _ = store.query(site_id=args.site_id, scenario="F02",
                            page_size=100000)

    tp = fp = fn = undetermined = 0
    matched_event_ids: set[str] = set()
    clip_covered = clip_total = 0

    for sample in manifest:
        label = sample.get("label", "")
        cam = sample.get("camera_id", "")
        s, e = sample.get("start", ""), sample.get("end", "")
        hit_events = [
            ev for ev in events
            if (not cam or ev.camera_id == cam)
            and _overlap(ev.event_time, ev.event_time, s, e)
        ]
        if label == "positive":
            confirmed = [ev for ev in hit_events if ev.stage.value in
                         ("escalated", "closed") and not
                         ev.detail.get("review_required")]
            if confirmed:
                tp += 1
                matched_event_ids.add(confirmed[0].event_id)
            else:
                fn += 1
        elif label == "hard_negative":
            if hit_events:
                fp += len(hit_events)
                matched_event_ids.update(ev.event_id for ev in hit_events)
            # 无上报 = 正确过滤，不计数
        else:
            undetermined += 1

    # 额外误报：未被任何标注样本匹配、且非待复核的确认上报
    for ev in events:
        if ev.event_id in matched_event_ids:
            continue
        if ev.stage.value in ("escalated",) and not ev.detail.get("review_required"):
            fp += 1

    # 录像覆盖率：有触发时刻且片段未缺失/未截断的事件占比
    for ev in events:
        clips = [x for x in ev.detail.get("evidence", [])
                 if x.get("kind") == "clip"]
        if not clips:
            continue
        clip_total += 1
        c = clips[0]
        if c.get("path") and not c.get("missing") and not c.get("truncated"):
            clip_covered += 1

    reported = tp + fp
    precision = tp / reported if reported else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    far_per_hour = fp / args.hours if args.hours else 0.0
    coverage = clip_covered / clip_total if clip_total else 0.0

    report = {
        "site_id": args.site_id, "scenario": "F02",
        "tp": tp, "fp": fp, "fn": fn, "undetermined": undetermined,
        "precision": round(precision, 4), "recall": round(recall, 4),
        "false_alarms_per_hour": round(far_per_hour, 3),
        "clip_total": clip_total, "clip_covered": clip_covered,
        "clip_coverage": round(coverage, 4),
        "pass": {
            "precision>=0.90": precision >= 0.90,
            "recall>=0.85": recall >= 0.85,
            "false_alarm<=0.5/h": far_per_hour <= 0.5,
            "clip_coverage>=0.98": coverage >= 0.98 if clip_total else True,
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if all(report["pass"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
