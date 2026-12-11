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
from urllib.parse import urlsplit, urlunsplit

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

_PUBLIC_EVIDENCE_STATUSES = {"pending", "ready", "truncated", "missing"}


def _evidence_id(event_id: str, stage: str, variant: str, kind: str) -> str:
    seed = f"{event_id}\0{stage}\0{variant}\0{kind}".encode("utf-8")
    return "evd_" + hashlib.sha256(seed).hexdigest()[:24]


def _public_status(value: str | None) -> str:
    value = str(value or "pending").lower()
    if value in _PUBLIC_EVIDENCE_STATUSES:
        return value
    if value in ("failed", "disabled", "corrupt", "unverified", "error"):
        return "missing"
    return "pending"


def _safe_source_uri(value: str | None) -> str:
    """Keep useful source identity without persisting URL credentials/tokens."""
    uri = str(value or "").strip()
    if not uri:
        return ""
    try:
        parsed = urlsplit(uri)
        if parsed.scheme.lower() in ("rtsp", "rtsps", "http", "https"):
            host = parsed.hostname
            if not host:
                return ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = parsed.port
            netloc = f"{host}:{port}" if port is not None else host
            return urlunsplit((
                parsed.scheme.lower(), netloc, parsed.path, "", ""))
    except ValueError:
        return ""
    return uri


class EventManager:
    def __init__(self, store: EventStore, evidence_dir: str, site_id: str,
                 notify_cb=None, audit=None, clip_recorder=None,
                 vlm_reviewer=None, source_uri: str = "",
                 time_info_cb=None):
        self.store = store
        self.evidence_dir = evidence_dir
        self.site_id = site_id
        self._notify_cb = notify_cb
        self._audit = audit
        self._clip_recorder = clip_recorder
        self._vlm_reviewer = vlm_reviewer
        self._time_info_cb = time_info_cb
        self._source_uri = _safe_source_uri(source_uri)
        self._by_key: dict[str, str] = {}   # 关联键 -> event_id
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()
        # clip worker 可并发回写同一事件的 raw/privacy variant。
        self._evidence_lock = threading.RLock()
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

    def has_open_key(self, key: str) -> bool:
        """Check whether an event association is still active."""
        event_id = self._by_key.get(str(key))
        ev = self.store.get(event_id) if event_id else None
        return ev is not None and ev.stage in (
            EventStage.NEW, EventStage.ESCALATED)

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
        """启动校验与 worker 证据回写使用同一专用锁。"""
        with self._evidence_lock:
            self._validate_evidence_index_unlocked()

    def _validate_evidence_index_unlocked(self) -> None:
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
                item.setdefault("variant", "privacy")
                item.setdefault("kind", "snapshot")
                item.setdefault("stage", "primary")
                item.setdefault("evidence_id", _evidence_id(
                    ev.event_id, str(item["stage"]), str(item["variant"]),
                    str(item["kind"])))
                item["status"] = _public_status(item.get("status"))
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
                    item["status"] = "missing"
                    item["integrity_error"] = "path_outside_evidence_dir"
                    corrupt += 1
                    continue
                if not os.path.isfile(resolved):
                    item["status"] = "missing"
                    item["integrity_error"] = "evidence_file_missing"
                    missing += 1
                    continue
                if not expected:
                    item["status"] = "missing"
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
                    item["status"] = "missing"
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
               fps: float = 10.0, detections=None,
               source_uri: str = "") -> Event | None:
        stage = _STAGE_BY_KIND.get(hit.kind)
        if stage is None:
            return None
        key = str(hit.payload.get("key", ""))
        p = hit.payload
        source_uri = _safe_source_uri(source_uri) or self._source_uri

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
                                 "review_required", "review_reason",
                                 "direction", "segment_id", "source_uri",
                                 "zone_kind", "density_per_m2",
                                 "peak_density_per_m2", "active_windows",
                                 "lane_id", "uncertain", "review_reasons",
                                 "phase", "phase_mode", "phase_source_ts",
                                 "phase_known", "timeline", "manual_takeover",
                                 "speed", "ped_in_conflict", "group_id")},
            )
            ev.detail["duration_s"] = 0.0
            ev.detail["history"] = [{"stage": stage.value, "ts": ev.event_time}]
            ev.detail["key"] = key
            ev.detail["last_ts"] = ev.event_time
            self._record_time_info(ev)
            if source_uri:
                ev.detail["source_uri"] = source_uri
            if key:
                self._by_key[key] = ev.event_id
            clip_job = self._attach_evidence(
                ev, frame, "new", fps, detections)
            self.store.upsert(ev)
            self._publish(ev)
            self._submit_clip(ev, clip_job)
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
        for field in ("candidate", "review_required", "review_reason",
                      "direction", "uncertain", "review_reasons"):
            if field in p:
                ev.detail[field] = p[field]
        if source_uri:
            ev.detail.setdefault("source_uri", source_uri)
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
            except (KeyError, TypeError, ValueError):
                pass
        clip_job = self._attach_evidence(
            ev, frame, stage.value, fps, detections)
        if stage in (EventStage.RECOVERED, EventStage.CLOSED):
            self._by_key.pop(key, None)
        self.store.upsert(ev)
        self._publish(ev)
        self._submit_clip(ev, clip_job)
        return ev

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
                         detections=None) -> dict | None:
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
            captured_iso = iso_from_ts(frame.ts) if frame is not None else ""
            ev.evidence_ref = path
            ev.detail.setdefault("evidence", []).append(
                {"evidence_id": _evidence_id(
                     ev.event_id, tag, "privacy", "snapshot"),
                 "stage": tag, "kind": "snapshot", "variant": "privacy",
                 "status": "ready", "path": path,
                 "sha256": digest,
                 "start_offset_s": 0.0, "end_offset_s": 0.0,
                 "start": captured_iso, "end": captured_iso,
                 "start_iso": captured_iso, "end_iso": captured_iso,
                 "actual_start": captured_iso, "actual_end": captured_iso,
                 "actual_start_iso": captured_iso,
                 "actual_end_iso": captured_iso,
                 "source_uri": str(ev.detail.get(
                     "source_uri", self._source_uri)),
                 "privacy_processed": privacy_processed,
                 "privacy_applied": privacy_applied})
        clip_job = None
        if self._clip_recorder is not None or ev.scenario == "F02":
            trigger_ts = frame.ts if frame is not None else None
            start_iso = (
                iso_from_ts(trigger_ts - self._clip_recorder.pre_s)
                if trigger_ts is not None and self._clip_recorder else "")
            end_iso = (
                iso_from_ts(trigger_ts + self._clip_recorder.post_s)
                if trigger_ts is not None and self._clip_recorder else "")
            stage_name = f"{tag}_clip"
            for variant in ("privacy", "raw"):
                clip_item = {
                    "evidence_id": _evidence_id(
                        ev.event_id, stage_name, variant, "clip"),
                    "stage": stage_name,
                    "variant": variant,
                    "kind": "clip",
                    "status": "pending",
                    "path": "",
                    "sha256": "",
                    "duration_s": 0.0,
                    "truncated": False,
                    "start_offset_s": -float(
                        getattr(self._clip_recorder, "pre_s", 0.0)),
                    "end_offset_s": float(
                        getattr(self._clip_recorder, "post_s", 0.0)),
                    "start_iso": start_iso,
                    "end_iso": end_iso,
                    "start": start_iso,
                    "end": end_iso,
                    "actual_start_iso": "",
                    "actual_end_iso": "",
                    "actual_start": "",
                    "actual_end": "",
                    "source_uri": str(ev.detail.get(
                        "source_uri", self._source_uri)),
                    "privacy_processed": variant == "privacy",
                    "privacy_applied": variant == "privacy",
                }
                if frame is None:
                    clip_item.update({
                        "status": "missing",
                        "error": "trigger_frame_missing",
                        "truncated": True,
                    })
                elif self._clip_recorder is None:
                    clip_item.update({
                        "status": "missing",
                        "error": "recorder_unavailable",
                        "truncated": True,
                    })
                ev.detail.setdefault("evidence", []).append(clip_item)
            if frame is not None and self._clip_recorder is not None:
                clip_job = {
                    "camera_id": ev.camera_id,
                    "event_id": ev.event_id,
                    "tag": tag,
                    "fps": fps,
                    "trigger_ts": frame.ts,
                    "source_uri": clip_item["source_uri"],
                }
        if (self._vlm_reviewer is not None and path
                and ev.stage is EventStage.NEW):
            self._vlm_reviewer.submit(ev.event_id, path)
        return clip_job

    def _submit_clip(self, ev: Event, job: dict | None) -> None:
        if job is None or self._clip_recorder is None:
            return
        self._clip_recorder.submit(
            job["camera_id"], job["event_id"], job["tag"], job["fps"],
            trigger_ts=job["trigger_ts"], done_cb=self._on_clip_done,
            source_uri=job["source_uri"])

    def _on_clip_done(self, event_id: str, tag: str, path: str,
                      digest: str, duration_s: float,
                      truncated: bool = False, start_iso: str = "",
                      end_iso: str = "", source_uri: str = "",
                      status: str = "ready", error: str = "",
                      actual_start_iso: str = "",
                      actual_end_iso: str = "",
                      variant: str = "privacy") -> None:
        with self._evidence_lock:
            self._update_clip_evidence(
                event_id, tag, path, digest, duration_s, truncated,
                start_iso, end_iso, source_uri, status, error,
                actual_start_iso, actual_end_iso, variant)

    def _update_clip_evidence(
            self, event_id: str, tag: str, path: str,
            digest: str, duration_s: float,
            truncated: bool = False, start_iso: str = "",
            end_iso: str = "", source_uri: str = "",
            status: str = "ready", error: str = "",
            actual_start_iso: str = "", actual_end_iso: str = "",
            variant: str = "privacy") -> None:
        ev = self.store.get(event_id)
        if ev is None:
            return
        stage_name = f"{tag}_clip"
        item = next((
            entry for entry in ev.detail.get("evidence", [])
            if entry.get("kind") == "clip"
            and entry.get("stage") == stage_name
            and entry.get("variant", "privacy") == variant
        ), None)
        if item is None:
            item = {
                "evidence_id": _evidence_id(
                    event_id, stage_name, variant, "clip"),
                "stage": stage_name, "kind": "clip", "variant": variant,
            }
            ev.detail.setdefault("evidence", []).append(item)
        item.update({
            "status": _public_status(status),
            "error": error,
            "path": path,
            "sha256": digest,
            "duration_s": duration_s,
            "truncated": bool(truncated),
            "start_iso": start_iso,
            "end_iso": end_iso,
            "start": start_iso,
            "end": end_iso,
            "actual_start_iso": actual_start_iso,
            "actual_end_iso": actual_end_iso,
            "actual_start": actual_start_iso,
            "actual_end": actual_end_iso,
            "source_uri": source_uri,
            "privacy_processed": variant == "privacy",
            "privacy_applied": variant == "privacy",
        })
        self.store.upsert(ev)
        if self._audit is not None:
            self._audit.log("evidence", "clip_saved", event_id=event_id,
                            tag=tag, status=status, error=error,
                            path=path, sha256=digest, truncated=truncated,
                            variant=variant)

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
