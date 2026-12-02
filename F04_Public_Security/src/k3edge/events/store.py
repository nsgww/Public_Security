"""事件存储：SQLite 落库与查询。

边界：只做 Event 的持久化与检索，不含状态机逻辑（在 manager）。
每个 event_id 一行，保存最新状态；阶段变迁历史在 detail["history"]。
"""
from __future__ import annotations

import json
import sqlite3
import threading

from ..domain import Event, EventStage, Severity

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    site_id TEXT, camera_id TEXT, scenario TEXT,
    stage TEXT, severity TEXT, event_time TEXT,
    rule_version TEXT, model_version TEXT, zone_id TEXT,
    count INTEGER, peak INTEGER,
    quality TEXT, evidence_ref TEXT, detail TEXT,
    ack_by TEXT, ack_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(event_time);
CREATE INDEX IF NOT EXISTS idx_events_scenario ON events(scenario);
"""

_OPEN_STAGES = (EventStage.NEW.value, EventStage.ESCALATED.value)


class EventStore:
    def __init__(self, db_path: str):
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(_SCHEMA)

    def upsert(self, ev: Event) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ev.event_id, ev.site_id, ev.camera_id, ev.scenario,
                 ev.stage.value, ev.severity.value, ev.event_time,
                 ev.rule_version, ev.model_version, ev.zone_id,
                 ev.count, ev.peak,
                 json.dumps(ev.quality, ensure_ascii=False), ev.evidence_ref,
                 json.dumps(ev.detail, ensure_ascii=False), ev.ack_by, ev.ack_note),
            )
            self._conn.commit()

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        return Event(
            event_id=row["event_id"], site_id=row["site_id"], camera_id=row["camera_id"],
            scenario=row["scenario"], stage=EventStage(row["stage"]),
            severity=Severity(row["severity"]), event_time=row["event_time"],
            rule_version=row["rule_version"], model_version=row["model_version"],
            zone_id=row["zone_id"], count=row["count"], peak=row["peak"],
            quality=json.loads(row["quality"] or "{}"), evidence_ref=row["evidence_ref"],
            detail=json.loads(row["detail"] or "{}"),
            ack_by=row["ack_by"], ack_note=row["ack_note"],
        )

    def get(self, event_id: str) -> Event | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        return self._row_to_event(row) if row else None

    def query(self, site_id: str = "", scenario: str = "", stage: str = "",
              since: str = "", until: str = "",
              page: int = 1, page_size: int = 50,
              active: bool = False) -> tuple[list[Event], int]:
        where, args = [], []
        if site_id:
            where.append("site_id=?")
            args.append(site_id)
        if scenario:
            where.append("scenario=?")
            args.append(scenario)
        if stage:
            where.append("stage=?")
            args.append(stage)
        if since:
            where.append("event_time>=?")
            args.append(since)
        if until:
            where.append("event_time<=?")
            args.append(until)
        if active:
            where.append(
                f"stage IN ({','.join('?' for _ in _OPEN_STAGES)})")
            args.extend(_OPEN_STAGES)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) FROM events{clause}", args).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT * FROM events{clause} "
                "ORDER BY COALESCE(json_extract(detail, '$.last_ts'), "
                "event_time) DESC LIMIT ? OFFSET ?",
                args + [page_size, (page - 1) * page_size]).fetchall()
        return [self._row_to_event(r) for r in rows], total

    def open_events(self, scenario: str = "", camera_id: str = "") -> list[Event]:
        placeholders = ",".join("?" for _ in _OPEN_STAGES)
        where = [f"stage IN ({placeholders})"]
        args: list = list(_OPEN_STAGES)
        if scenario:
            where.append("scenario=?")
            args.append(scenario)
        if camera_id:
            where.append("camera_id=?")
            args.append(camera_id)
        clause = " WHERE " + " AND ".join(where)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM events{clause} "
                "ORDER BY COALESCE(json_extract(detail, '$.last_ts'), "
                "event_time) DESC", args).fetchall()
        return [self._row_to_event(row) for row in rows]

    def count_open(self) -> int:
        with self._lock:
            placeholders = ",".join("?" for _ in _OPEN_STAGES)
            return self._conn.execute(
                f"SELECT COUNT(*) FROM events "
                f"WHERE stage IN ({placeholders})",
                _OPEN_STAGES).fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
