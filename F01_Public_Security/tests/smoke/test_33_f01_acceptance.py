"""Smoke 33: F01 acceptance metrics match predictions to annotations."""
from __future__ import annotations

import csv
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from f01_acceptance import evaluate  # noqa: E402


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="k3t33_"))
    events = tmp / "events.csv"
    truth = tmp / "truth.csv"
    write_csv(
        events,
        ["event_id", "event_time", "camera_id", "zone_id", "peak"],
        [
            {"event_id": "p1", "event_time": "2026-12-02T10:00:00+08:00",
             "camera_id": "cam1", "zone_id": "z1", "peak": 21},
            {"event_id": "p1", "event_time": "2026-12-02T10:00:10+08:00",
             "camera_id": "cam1", "zone_id": "z1", "peak": 24},
            {"event_id": "p2", "event_time": "2026-12-02T11:00:00+08:00",
             "camera_id": "cam1", "zone_id": "z2", "peak": 8},
        ],
    )
    write_csv(
        truth,
        ["gt_id", "event_time", "camera_id", "zone_id", "peak"],
        [
            {"gt_id": "g1", "event_time": "2026-12-02T10:00:05+08:00",
             "camera_id": "cam1", "zone_id": "z1", "peak": 22},
        ],
    )
    result = evaluate(str(events), str(truth), tolerance_s=15)
    assert result["tp"] == 1 and result["fp"] == 1 and result["fn"] == 0
    assert result["precision"] == 0.5 and result["recall"] == 1.0
    assert result["peak_mae"] == 2.0
    assert result["false_alarms_per_hour"] is None
    assert result["observation_hours"] is None
    assert "by_condition" not in result

    write_csv(
        events,
        ["event_id", "event_time", "camera_id", "zone_id", "peak",
         "condition", "observation_start", "observation_end"],
        [
            {"event_id": "p1", "event_time": "2026-12-02T10:00:00+08:00",
             "camera_id": "cam1", "zone_id": "z1", "peak": 21,
             "condition": "散步", "observation_start": "2026-12-02T10:00:00+08:00",
             "observation_end": "2026-12-02T12:00:00+08:00"},
            {"event_id": "p2", "event_time": "2026-12-02T11:00:00+08:00",
             "camera_id": "cam1", "zone_id": "z2", "peak": 8,
             "condition": "雨夜", "observation_start": "2026-12-02T10:00:00+08:00",
             "observation_end": "2026-12-02T12:00:00+08:00"},
        ],
    )
    write_csv(
        truth,
        ["gt_id", "event_time", "camera_id", "zone_id", "peak",
         "condition", "observation_start", "observation_end"],
        [
            {"gt_id": "g1", "event_time": "2026-12-02T10:00:05+08:00",
             "camera_id": "cam1", "zone_id": "z1", "peak": 22,
             "condition": "散步", "observation_start": "2026-12-02T10:00:00+08:00",
             "observation_end": "2026-12-02T12:00:00+08:00"},
        ],
    )
    grouped = evaluate(str(events), str(truth), tolerance_s=15)
    assert grouped["observation_hours"] == 2.0
    assert grouped["false_alarms_per_hour"] == 0.5
    assert grouped["by_condition"]["散步"]["tp"] == 1
    assert grouped["by_condition"]["雨夜"]["fp"] == 1
    assert grouped["by_condition"]["雨夜"]["false_alarms_per_hour"] == 0.5
    print("f01 acceptance ok")


if __name__ == "__main__":
    main()
