"""事件管理器：状态机 + 关联去重 + 证据（快照+短片） + 通知扇出。

状态机：NEW → ESCALATED → RECOVERED → CLOSED（ack 结案）；
F02 的"疑似放弃"走 NEW → CLOSED(reason=aborted)。
关联：规则命中的 payload["key"] 决定"同一轮"事件共用一个 event_id；
event_new 开新一轮（新 ID），recover/close 结束当前关联键。
边界：不直接发 HTTP；短片编码经注入的 clip_recorder 异步完成，不阻塞实时链路；
通知经注入的 notify_cb 扇出（outbox 负责去重补传）。
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
import queue
import threading
import time

from ..domain import Event, EventStage, iso_from_ts
from ..rules.engine import RuleHit
from .evidence import cleanup_partial_snapshots, save_snapshot
from .privacy import protect_privacy
from .store import EventStore

_STAGE_BY_KIND = {
    "event_new": EventStage.NEW,
    "event_escalate": EventStage.ESCALATED,
    "event_recover": EventStage.RECOVERED,
    "event_close": EventStage.CLOSED,
}


class EventManager:
    def __init__(self, store: EventStore, evidence_dir: str, site_id: str,
                 notify_cb=None, audit=None, clip_recorder=None,
                 vlm_reviewer=None, time_info_cb=None):
        self.store = store
        self.evidence_dir = evidence_dir
        self.site_id = site_id
        self._notify_cb = notify_cb
        self._audit = audit
        self._clip_recorder = clip_recorder
        self._vlm_reviewer = vlm_reviewer
        self._time_info_cb = time_info_cb
        self._by_key: dict[str, str] = {}   # 关联键 -> event_id
        self._duration_write_mono: dict[str, float] = {}
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._restore_open_keys()
        self._validate_evidence_index()

    def _restore_open_keys(self) -> None:
        """重启后恢复活动事件关联，保证升级/恢复仍能闭合原事件。"""
        for ev in self.store.open_events():
            key = str(ev.detail.get("key", "") or "")
            if not key:
                zone_kind = str(ev.detail.get("zone_kind", "") or "")
                if ev.scenario == "F01" and ev.zone_id and zone_kind:
                    key = f"F01:{zone_kind}:{ev.zone_id}"
                elif ev.scenario == "F02" and ev.zone_id:
                    key = f"F02:{ev.zone_id}"
            if key and key not in self._by_key:
                self._by_key[key] = ev.event_id
            if ev.scenario == "F01":
                self._duration_write_mono[ev.event_id] = time.monotonic()

    def _record_time_info(self, ev: Event) -> None:
        if self._time_info_cb is None:
            return
        try:
            info = dict(self._time_info_cb() or {})
        except Exception:
            info = {}
        ev.detail["time"] = {
            "source": info.get("source", "unavailable"),
            "sync_status": info.get("sync_status", "unavailable"),
            "offset_ms": info.get("offset_ms"),
            "sampled_at": info.get("sampled_at"),
            "clock_jump": bool(info.get("clock_jump", False)),
            "timestamp_basis": "host_system_clock",
        }

    def _validate_evidence_index(self) -> None:
        """Check indexed evidence files and digests once during startup."""
        root = os.path.realpath(self.evidence_dir)
        os.makedirs(root, exist_ok=True)
        removed = cleanup_partial_snapshots(root)
        if removed and self._audit is not None:
            self._audit.log(
                "evidence", "partial_snapshot_cleanup", removed=removed)
        checked_at = datetime.now().astimezone().isoformat(
            timespec="milliseconds")
        for ev in self.store.all_events():
            evidence = ev.detail.get("evidence", [])
            if not isinstance(evidence, list):
                evidence = []
                ev.detail["evidence"] = evidence
            if (ev.evidence_ref and not any(
                    isinstance(item, dict)
                    and item.get("path") == ev.evidence_ref
                    for item in evidence)):
                evidence.append({
                    "kind": "snapshot", "stage": "primary",
                    "path": ev.evidence_ref, "sha256": "",
                })

            missing = corrupt = unverified = 0
            for item in evidence:
                if not isinstance(item, dict):
                    continue
                if item.get("status") == "disabled":
                    continue
                path = str(item.get("path") or "")
                expected = str(item.get("sha256") or "").lower()
                if not path:
                    if item.get("status") in ("pending", None, ""):
                        item["status"] = "missing"
                        item["integrity_error"] = "restart_no_evidence_path"
                        missing += 1
                    continue
                resolved = os.path.realpath(path)
                try:
                    inside_root = os.path.commonpath(
                        [root, resolved]) == root
                except ValueError:
                    inside_root = False
                if not inside_root:
                    item["status"] = "corrupt"
                    item["integrity_error"] = "path_outside_evidence_dir"
                    corrupt += 1
                    continue
                if not os.path.isfile(resolved):
                    item["status"] = "missing"
                    item["integrity_error"] = "evidence_file_missing"
                    missing += 1
                    continue
                if not expected:
                    item["status"] = "unverified"
                    item["integrity_error"] = "sha256_missing"
                    unverified += 1
                    continue
                digest = hashlib.sha256()
                try:
                    with open(resolved, "rb") as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(chunk)
                except OSError:
                    item["status"] = "missing"
                    item["integrity_error"] = "evidence_file_unreadable"
                    missing += 1
                    continue
                if digest.hexdigest() != expected:
                    item["status"] = "corrupt"
                    item["integrity_error"] = "sha256_mismatch"
                    corrupt += 1
                else:
                    item["status"] = "ready"
                    item.pop("integrity_error", None)

            status = "ok" if not (missing or corrupt or unverified) else "degraded"
            previous = ev.detail.get("evidence_integrity", {})
            result = {
                "status": status, "checked_at": checked_at,
                "missing": missing, "corrupt": corrupt,
                "unverified": unverified,
            }
            if previous != result:
                ev.detail["evidence_integrity"] = result
                self.store.upsert(ev)
            if status != "ok" and self._audit is not None:
                self._audit.log(
                    "evidence", "startup_integrity_failed",
                    event_id=ev.event_id, **result)

    def has_open_key(self, key: str) -> bool:
        """Check whether an event association is still active."""
        event_id = self._by_key.get(str(key))
        ev = self.store.get(event_id) if event_id else None
        return ev is not None and ev.stage in (
            EventStage.NEW, EventStage.ESCALATED)

    # ---------------- SSE 订阅 ----------------

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def _publish(self, ev: Event) -> None:
        d = ev.to_dict()
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(d)
            except queue.Full:
                pass
        if self._notify_cb is not None:
            self._notify_cb(ev)

    # ---------------- 规则命中入口 ----------------

    def on_hit(self, hit: RuleHit, *, camera_id: str, scenario: str,
               rule_version: str, model_version: str, frame=None,
               fps: float = 10.0, detections=None) -> Event | None:
        stage = _STAGE_BY_KIND.get(hit.kind)
        if stage is None:
            return None
        key = str(hit.payload.get("key", ""))
        p = hit.payload

        if stage is EventStage.NEW:
            ev = Event(
                event_id=Event.new_id(), site_id=self.site_id, camera_id=camera_id,
                scenario=scenario, stage=EventStage.NEW, severity=hit.severity,
                event_time=iso_from_ts(hit.ts), rule_version=rule_version,
                model_version=model_version, zone_id=str(p.get("zone_id", "")),
                count=int(p.get("count", 0)), peak=int(p.get("peak", p.get("count", 0))),
                quality=dict(p.get("quality", {})),
                detail={k: v for k, v in p.items()
                        if k in ("track_id", "candidate", "reason",
                                 "zone_kind", "density_per_m2",
                                 "peak_density_per_m2", "active_windows",
                                 "lane_id", "uncertain", "review_reasons",
                                 "phase", "phase_mode", "phase_source_ts",
                                 "phase_known", "timeline", "manual_takeover",
                                 "speed", "ped_in_conflict", "group_id",
                                 "device_anomaly", "source_state")},
            )
            ev.detail["duration_s"] = 0.0
            ev.detail["duration_updated_at"] = ev.event_time
            ev.detail["history"] = [{"stage": stage.value, "ts": ev.event_time}]
            ev.detail["key"] = key
            ev.detail["last_ts"] = ev.event_time
            self._record_time_info(ev)
            if key:
                self._by_key[key] = ev.event_id
            self._duration_write_mono[ev.event_id] = time.monotonic()
            self._attach_evidence(ev, frame, "new", fps, detections)
            self.store.upsert(ev)
            self._publish(ev)
            return ev

        # 后续阶段：按关联键找既有事件
        event_id = self._by_key.get(key)
        ev = self.store.get(event_id) if event_id else None
        if ev is None:
            return None  # 没有对应的新建事件（例如重启后恢复），忽略
        ev.stage = stage
        ev.status_version += 1
        ev.severity = hit.severity
        if "count" in p:
            ev.count = int(p["count"])
        if "peak" in p:
            ev.peak = int(p["peak"])
        elif "count" in p:
            ev.peak = max(ev.peak, int(p["count"]))
        if "reason" in p:
            ev.detail["reason"] = p["reason"]
        for field in ("device_anomaly", "source_state"):
            if field in p:
                ev.detail[field] = p[field]
        if stage in (EventStage.NEW, EventStage.ESCALATED):
            for field in ("density_per_m2", "peak_density_per_m2",
                          "zone_kind"):
                if field in p:
                    ev.detail[field] = p[field]
            if p.get("quality"):
                ev.quality.update(dict(p["quality"]))
        occurred_at = iso_from_ts(hit.ts)
        ev.detail["last_ts"] = occurred_at
        self._record_time_info(ev)
        ev.detail.setdefault("history", []).append(
            {"stage": stage.value, "ts": occurred_at,
             "count": ev.count, "peak": ev.peak})
        history = ev.detail.get("history", [])
        if history:
            try:
                started = datetime.fromisoformat(history[0]["ts"])
                current = datetime.fromisoformat(occurred_at)
                ev.detail["duration_s"] = round(
                    max(0.0, (current - started).total_seconds()), 1)
                ev.detail["duration_updated_at"] = occurred_at
            except (KeyError, TypeError, ValueError):
                pass
        self._attach_evidence(ev, frame, stage.value, fps, detections)
        if stage in (EventStage.RECOVERED, EventStage.CLOSED):
            self._by_key.pop(key, None)
            self._duration_write_mono.pop(ev.event_id, None)
        else:
            self._duration_write_mono[ev.event_id] = time.monotonic()
        self.store.upsert(ev)
        self._publish(ev)
        return ev

    def update_active_durations(self, camera_id: str, ts: float,
                                now_mono: float | None = None,
                                min_write_interval_s: float = 1.0) -> int:
        """Persist active F01 elapsed time at a bounded rate for live UIs."""
        now_mono = time.monotonic() if now_mono is None else float(now_mono)
        updated = 0
        for ev in self.store.open_events(scenario="F01", camera_id=camera_id):
            try:
                started = datetime.fromisoformat(ev.event_time).timestamp()
            except (TypeError, ValueError):
                continue
            duration = round(max(0.0, float(ts) - started), 1)
            last_write = self._duration_write_mono.get(ev.event_id, 0.0)
            if (duration <= float(ev.detail.get("duration_s", 0.0) or 0.0)
                    or now_mono - last_write < min_write_interval_s):
                continue
            ev.detail["duration_s"] = duration
            ev.detail["duration_updated_at"] = iso_from_ts(ts)
            self.store.upsert(ev)
            self._duration_write_mono[ev.event_id] = now_mono
            updated += 1
        return updated

    def close_open_for_threshold_change(
            self, *, camera_id: str, scenario: str,
            categories: set[str] | None = None,
            by: str = "system") -> list[Event]:
        """阈值变更时结束旧一轮活动事件，避免旧门限事件继续占用列表。"""
        closed = []
        stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        reason = "zone_changed" if by == "zone_update" else "threshold_changed"
        for ev in self.store.open_events(
                scenario=scenario, camera_id=camera_id):
            zone_kind = str(ev.detail.get("zone_kind", "") or "")
            if categories is not None and zone_kind not in categories:
                continue
            ev.stage = EventStage.CLOSED
            ev.status_version += 1
            ev.ack_by = by
            ev.ack_note = "threshold_changed"
            ev.detail["close_reason"] = reason
            ev.ack_note = reason
            ev.detail["last_ts"] = stamp
            ev.detail.setdefault("history", []).append({
                "stage": EventStage.CLOSED.value,
                "ts": stamp,
                "by": by,
                "reason": reason,
            })
            self.store.upsert(ev)
            self._publish(ev)
            closed.append(ev)
        open_ids = {
            ev.event_id for ev in self.store.open_events(
                scenario=scenario, camera_id=camera_id)
        }
        self._by_key = {
            key: event_id for key, event_id in self._by_key.items()
            if event_id in open_ids
        }
        if self._audit is not None:
            self._audit.log(
                by, "threshold_change_event_close",
                camera_id=camera_id, scenario=scenario,
                reason=reason,
                event_ids=[ev.event_id for ev in closed])
        return closed

    def _attach_evidence(self, ev: Event, frame, tag: str, fps: float,
                         detections=None) -> None:
        image = frame.image if frame is not None else None
        regions = []
        if image is not None:
            image, regions = protect_privacy(
                image, detections, policy="balanced")
        privacy_processed = image is not None
        privacy_applied = bool(regions)
        ev.detail["privacy"] = {
            "processed": privacy_processed,
            "applied": privacy_applied,
            "policy": "balanced",
            "regions": regions,
            "dedicated_regions": [
                region for region in regions
                if region.get("kind") in ("face", "plate")
            ],
        }
        path, digest = save_snapshot(image, self.evidence_dir, ev.event_id, tag)
        if path:
            ev.evidence_ref = path
            ev.detail.setdefault("evidence", []).append(
                {"stage": tag, "kind": "snapshot", "path": path,
                 "sha256": digest,
                 "privacy_processed": privacy_processed,
                 "privacy_applied": privacy_applied})
        if self._clip_recorder is not None and image is not None:
            trigger_ts = frame.ts if frame is not None else None
            self._clip_recorder.submit(ev.camera_id, ev.event_id, tag, fps,
                                       trigger_ts=trigger_ts,
                                       done_cb=self._on_clip_done)
        if (self._vlm_reviewer is not None and path
                and ev.stage is EventStage.NEW):
            self._vlm_reviewer.submit(ev.event_id, path)

    def _on_clip_done(self, event_id: str, tag: str, path: str,
                      digest: str, duration_s: float,
                      truncated: bool = False, start_iso: str = "",
                      end_iso: str = "", source_uri: str = "") -> None:
        ev = self.store.get(event_id)
        if ev is None:
            return
        ev.detail.setdefault("evidence", []).append({
            "stage": f"{tag}_clip", "kind": "clip", "path": path,
            "sha256": digest, "duration_s": duration_s,
            "truncated": truncated, "start_iso": start_iso,
            "end_iso": end_iso, "source_uri": source_uri,
            "privacy_processed": bool(getattr(
                self._clip_recorder, "privacy_evidence", False)),
            "privacy_applied": bool(getattr(
                self._clip_recorder, "privacy_evidence", False)),
        })
        self.store.upsert(ev)
        if self._audit is not None:
            self._audit.log("evidence", "clip_saved", event_id=event_id,
                            tag=tag, path=path, sha256=digest,
                            truncated=truncated)

    # ---------------- 人工处置 ----------------

    def ack(self, event_id: str, by: str, note: str = "",
            result: str = "ack") -> Event:
        ev = self.store.get(event_id)
        if ev is None:
            raise KeyError(event_id)
        if ev.stage is EventStage.CLOSED:
            raise ValueError("event_already_closed")
        if result not in ("ack", "reject"):
            raise ValueError("invalid_disposition_result")
        ev.stage = EventStage.CLOSED
        ev.status_version += 1
        ev.ack_by = by
        ev.ack_note = note
        ev.detail["disposition_result"] = result
        ev.detail.setdefault("history", []).append(
            {"stage": EventStage.CLOSED.value, "ts": ev.event_time, "by": by,
             "result": result})
        self.store.upsert(ev)
        if self._audit is not None:
            self._audit.log(by, f"event_{result}", event_id=event_id, note=note)
        self._publish(ev)
        return ev
