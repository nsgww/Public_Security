"""事件存储：SQLite 落库与查询。

边界：只做 Event 的持久化与检索，不含状态机逻辑（在 manager）。
每个 event_id 一行，保存最新状态；阶段变迁历史在 detail["history"]。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone

from ..domain import Event, EventStage, Severity

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    site_id TEXT, camera_id TEXT, scenario TEXT,
    stage TEXT, severity TEXT, event_time TEXT,
    rule_version TEXT, model_version TEXT, zone_id TEXT,
    count INTEGER, peak INTEGER,
    quality TEXT, evidence_ref TEXT, detail TEXT,
    ack_by TEXT, ack_note TEXT,
    status_version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(event_time);
CREATE INDEX IF NOT EXISTS idx_events_scenario ON events(scenario);
"""

_OPEN_STAGES = (EventStage.NEW.value, EventStage.ESCALATED.value)
_NON_OPERATOR_ACKS = ("", "system", "zone_update", "threshold_changed")


def _query_time_utc(value: str) -> datetime:
    """Parse an aware ISO 8601 query bound; naive timestamps are ambiguous."""
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid_iso8601_time") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timezone_required")
    return parsed.astimezone(timezone.utc)


class EventStore:
    def __init__(self, db_path: str, audit=None):
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._audit = audit
        try:
            integrity = [
                str(row[0]) for row in
                self._conn.execute("PRAGMA integrity_check").fetchall()
            ]
            ok = integrity == ["ok"]
            self.integrity_status = {
                "status": "ok" if ok else "failed",
                "details": integrity,
            }
        except sqlite3.DatabaseError as exc:
            self.integrity_status = {
                "status": "failed", "details": [str(exc)],
            }
        if self.integrity_status["status"] != "ok" and self._audit is not None:
            self._audit.log(
                "event_store", "integrity_check_failed",
                details=self.integrity_status["details"])
        with self._lock:
            self._conn.executescript(_SCHEMA)
            columns = {
                row["name"] for row in self._conn.execute(
                    "PRAGMA table_info(events)").fetchall()
            }
            if "status_version" not in columns:
                self._conn.execute(
                    "ALTER TABLE events ADD COLUMN status_version "
                    "INTEGER NOT NULL DEFAULT 1")
                self._conn.commit()

    def upsert(self, ev: Event) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO events "
                "(event_id, site_id, camera_id, scenario, stage, severity, "
                "event_time, rule_version, model_version, zone_id, count, peak, "
                "quality, evidence_ref, detail, ack_by, ack_note, status_version) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ev.event_id, ev.site_id, ev.camera_id, ev.scenario,
                 ev.stage.value, ev.severity.value, ev.event_time,
                 ev.rule_version, ev.model_version, ev.zone_id,
                 ev.count, ev.peak,
                 json.dumps(ev.quality, ensure_ascii=False), ev.evidence_ref,
                 json.dumps(ev.detail, ensure_ascii=False), ev.ack_by, ev.ack_note,
                 ev.status_version),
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
            status_version=int(row["status_version"] or 1),
        )

    def get(self, event_id: str) -> Event | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        return self._row_to_event(row) if row else None

    def all_events(self) -> list[Event]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events ORDER BY event_time, event_id"
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def query(self, site_id: str = "", scenario: str = "", stage: str = "",
              since: str = "", until: str = "",
              page: int = 1, page_size: int = 50,
              active: bool = False, ack: str = "", *,
              point_id: str = "", camera_id: str = "",
              disposition_status: str = "") -> tuple[list[Event], int]:
        if page < 1:
            raise ValueError("page_must_be_positive")
        if page_size < 1 or page_size > 200:
            raise ValueError("page_size_out_of_range")
        if site_id and point_id and site_id != point_id:
            raise ValueError("conflicting_point_id")
        point_id = point_id or site_id
        valid_stages = {item.value for item in EventStage}
        if stage and stage not in valid_stages:
            raise ValueError("invalid_stage")
        if ack and disposition_status and ack != disposition_status:
            raise ValueError("conflicting_disposition_status")
        disposition_status = disposition_status or ack
        if disposition_status not in ("", "pending", "acknowledged"):
            raise ValueError("invalid_disposition_status")

        since_dt = _query_time_utc(since) if since else None
        until_dt = _query_time_utc(until) if until else None
        if since_dt and until_dt and since_dt > until_dt:
            raise ValueError("since_after_until")

        where, args = [], []
        if point_id:
            where.append("site_id=?")
            args.append(point_id)
        if camera_id:
            where.append("camera_id=?")
            args.append(camera_id)
        if scenario:
            where.append("scenario=?")
            args.append(scenario)
        if stage:
            where.append("stage=?")
            args.append(stage)
        if since_dt:
            where.append("julianday(event_time)>=julianday(?)")
            args.append(since_dt.isoformat())
        if until_dt:
            where.append("julianday(event_time)<=julianday(?)")
            args.append(until_dt.isoformat())
        if disposition_status == "pending":
            placeholders = ",".join("?" for _ in _NON_OPERATOR_ACKS)
            where.append(f"(ack_by IS NULL OR ack_by IN ({placeholders}))")
            args.extend(_NON_OPERATOR_ACKS)
        elif disposition_status == "acknowledged":
            placeholders = ",".join("?" for _ in _NON_OPERATOR_ACKS)
            where.append(f"(ack_by IS NOT NULL AND ack_by NOT IN ({placeholders}))")
            args.extend(_NON_OPERATOR_ACKS)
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
                "ORDER BY CASE "
                "WHEN json_type(detail, '$.last_ts') IN ('integer','real') "
                "THEN CAST(json_extract(detail, '$.last_ts') AS REAL)"
                "/86400.0+2440587.5 "
                "ELSE COALESCE(julianday(json_extract(detail, '$.last_ts')),"
                "julianday(event_time)) END DESC, event_id DESC "
                "LIMIT ? OFFSET ?",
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
