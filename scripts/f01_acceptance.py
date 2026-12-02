"""F01 事件级验收统计：精确率、召回率、人数 MAE、单位时间误报。"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import json
from pathlib import Path


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _latest_events(path: str) -> list[dict]:
    latest = {}
    with open(path, newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            event_id = row.get("event_id", "").strip()
            event_time = row.get("event_time", "").strip()
            if not event_id or not event_time:
                continue
            row["_dt"] = _time(event_time)
            current = latest.get(event_id)
            if current is None or row["_dt"] >= current["_dt"]:
                latest[event_id] = row
    return sorted(latest.values(), key=lambda item: item["_dt"])


def evaluate(event_csv: str, truth_csv: str,
             tolerance_s: float = 30.0) -> dict:
    predictions = _latest_events(event_csv)
    with open(truth_csv, newline="", encoding="utf-8-sig") as stream:
        truth = list(csv.DictReader(stream))
    for index, row in enumerate(truth):
        row["_id"] = row.get("gt_id") or f"gt-{index + 1}"
        row["_dt"] = _time(row["event_time"])

    unmatched = set(range(len(truth)))
    matches = []
    for prediction in predictions:
        best = None
        for index in unmatched:
            candidate = truth[index]
            camera_ok = (
                not candidate.get("camera_id")
                or candidate["camera_id"] == prediction.get("camera_id"))
            zone_ok = (
                not candidate.get("zone_id")
                or candidate["zone_id"] == prediction.get("zone_id"))
            delta = abs((prediction["_dt"] - candidate["_dt"]).total_seconds())
            if camera_ok and zone_ok and delta <= tolerance_s:
                if best is None or delta < best[0]:
                    best = (delta, index)
        if best is None:
            continue
        unmatched.remove(best[1])
        matches.append((prediction, truth[best[1]], best[0]))

    errors = []
    for prediction, truth_row, _ in matches:
        try:
            predicted_peak = int(float(prediction.get("peak") or 0))
            actual_peak = int(float(truth_row.get("peak") or 0))
            if actual_peak >= 0:
                errors.append(abs(predicted_peak - actual_peak))
        except ValueError:
            continue

    tp = len(matches)
    fp = len(predictions) - tp
    fn = len(truth) - tp
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    times = [row["_dt"] for row in truth]
    if len(times) < 2:
        hours = 1.0
    else:
        hours = max((max(times) - min(times)).total_seconds() / 3600.0, 1 / 60)
    return {
        "predictions": len(predictions),
        "ground_truth": len(truth),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "peak_mae": round(sum(errors) / len(errors), 3) if errors else None,
        "false_alarms_per_hour": round(fp / hours, 3),
        "match_tolerance_s": tolerance_s,
        "matches": [
            {
                "event_id": prediction.get("event_id", ""),
                "gt_id": truth_row["_id"],
                "camera_id": prediction.get("camera_id", ""),
                "zone_id": prediction.get("zone_id", ""),
                "delta_s": round(delta, 3),
            }
            for prediction, truth_row, delta in matches
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="F01 事件级验收统计")
    parser.add_argument("--events", required=True, help="事件 CSV")
    parser.add_argument("--truth", required=True, help="人工标注 CSV")
    parser.add_argument("--tolerance-s", type=float, default=30.0)
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    result = evaluate(args.events, args.truth, args.tolerance_s)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
