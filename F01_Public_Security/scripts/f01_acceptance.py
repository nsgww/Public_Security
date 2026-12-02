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


def _read_truth(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as stream:
        truth = list(csv.DictReader(stream))
    for index, row in enumerate(truth):
        row["_id"] = row.get("gt_id") or f"gt-{index + 1}"
        row["_dt"] = _time(row["event_time"])
    return truth


def _condition(row: dict) -> str:
    return str(row.get("condition", "") or "").strip() or "未标注"


def _observation_hours(rows: list[dict]) -> float | None:
    starts = []
    ends = []
    for row in rows:
        start = str(row.get("observation_start", "") or "").strip()
        end = str(row.get("observation_end", "") or "").strip()
        if start and end:
            starts.append(_time(start))
            ends.append(_time(end))
    if not starts:
        return None
    hours = (max(ends) - min(starts)).total_seconds() / 3600.0
    return hours if hours > 0 else None


def _evaluate_records(predictions: list[dict], truth: list[dict],
                      tolerance_s: float,
                      observation_hours: float | None) -> dict:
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
            prediction_condition = str(
                prediction.get("condition", "") or "").strip()
            truth_condition = str(
                candidate.get("condition", "") or "").strip()
            condition_ok = (
                not prediction_condition or not truth_condition
                or prediction_condition == truth_condition)
            delta = abs((prediction["_dt"] - candidate["_dt"]).total_seconds())
            if camera_ok and zone_ok and condition_ok and delta <= tolerance_s:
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
    return {
        "predictions": len(predictions),
        "ground_truth": len(truth),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "peak_mae": round(sum(errors) / len(errors), 3) if errors else None,
        "false_alarms_per_hour": (
            round(fp / observation_hours, 3)
            if observation_hours is not None and observation_hours > 0
            else None),
        "observation_hours": (
            round(observation_hours, 4)
            if observation_hours is not None and observation_hours > 0
            else None),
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


def evaluate(event_csv: str, truth_csv: str,
             tolerance_s: float = 30.0,
             observation_hours: float | None = None) -> dict:
    predictions = _latest_events(event_csv)
    truth = _read_truth(truth_csv)
    if observation_hours is not None and observation_hours <= 0:
        raise ValueError("observation_hours must be positive")

    hours = observation_hours
    if hours is None:
        hours = _observation_hours(predictions + truth)
    result = _evaluate_records(predictions, truth, tolerance_s, hours)

    all_rows = predictions + truth
    conditions = {
        _condition(row)
        for row in all_rows
        if str(row.get("condition", "") or "").strip()
    }
    if conditions:
        if any(not str(row.get("condition", "") or "").strip()
               for row in all_rows):
            conditions.add("未标注")
        groups = {}
        for label in sorted(conditions):
            group_predictions = [
                row for row in predictions if _condition(row) == label]
            group_truth = [row for row in truth if _condition(row) == label]
            # A global duration cannot safely be apportioned across conditions.
            group_hours = _observation_hours(
                group_predictions + group_truth)
            groups[label] = _evaluate_records(
                group_predictions, group_truth, tolerance_s, group_hours)
        result["by_condition"] = groups
    result["false_alarm_rate_note"] = (
        "需要提供 --observation-hours 或 CSV 的 observation_start/"
        "observation_end；未提供时不计算每小时误报率。"
        if result["observation_hours"] is None else (
            "总体时长已提供；条件分组每小时误报率需要各条件自己的 "
            "observation_start/observation_end。"
            if any(group["observation_hours"] is None
                   for group in result.get("by_condition", {}).values())
            else ""))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="F01 事件级验收统计")
    parser.add_argument("--events", required=True, help="事件 CSV")
    parser.add_argument("--truth", required=True, help="人工标注 CSV")
    parser.add_argument("--tolerance-s", type=float, default=30.0)
    parser.add_argument(
        "--observation-hours", type=float, default=None,
        help="人工核验覆盖的总时长（小时）；未提供时读取 CSV 的 "
             "observation_start/observation_end 字段")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    result = evaluate(args.events, args.truth, args.tolerance_s,
                      args.observation_hours)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
