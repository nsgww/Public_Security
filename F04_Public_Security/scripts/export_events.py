"""导出事件库为 CSV，供 F01 验收统计或人工复核使用。"""
from __future__ import annotations

import argparse
import csv
import sqlite3


FIELDS = [
    "event_id", "event_time", "site_id", "camera_id", "scenario",
    "zone_id", "stage", "severity", "count", "peak", "rule_version",
    "model_version", "quality", "evidence_ref", "detail",
]


def main() -> None:
    parser = argparse.ArgumentParser(description="导出事件 SQLite 为 CSV")
    parser.add_argument("--db", default="data/events.db")
    parser.add_argument("--output", required=True)
    parser.add_argument("--scenario", default="F01")
    args = parser.parse_args()
    connection = sqlite3.connect(args.db)
    connection.row_factory = sqlite3.Row
    sql = "SELECT * FROM events"
    params = ()
    if args.scenario:
        sql += " WHERE scenario=?"
        params = (args.scenario,)
    sql += " ORDER BY event_time"
    rows = connection.execute(sql, params).fetchall()
    with open(args.output, "w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(row))
    connection.close()
    print(f"exported {len(rows)} events -> {args.output}")


if __name__ == "__main__":
    main()
