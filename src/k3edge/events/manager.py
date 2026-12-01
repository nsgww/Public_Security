"""事件管理器：状态机 + 关联去重 + 证据（快照+短片） + 通知扇出。

状态机：NEW → ESCALATED → RECOVERED → CLOSED（ack 结案）；
F02 的"疑似放弃"走 NEW → CLOSED(reason=aborted)。
关联：规则命中的 payload["key"] 决定"同一轮"事件共用一个 event_id；
event_new 开新一轮（新 ID），recover/close 结束当前关联键。
边界：不直接发 HTTP；短片编码经注入的 clip_recorder 异步完成，不阻塞实时链路；
通知经注入的 notify_cb 扇出（outbox 负责去重补传）。
"""
from __future__ import annotations

import queue
import threading

from ..domain import Event, EventStage, iso_from_ts
from ..rules.engine import RuleHit
from .evidence import save_snapshot
from .store import EventStore

_STAGE_BY_KIND = {
    "event_new": EventStage.NEW,
    "event_escalate": EventStage.ESCALATED,
    "event_recover": EventStage.RECOVERED,
    "event_close": EventStage.CLOSED,
}


class EventManager:
    def __init__(self, store: EventStore, evidence_dir: str, site_id: str,
                 notify_cb=None, audit=None, clip_recorder=None):
        self.store = store
        self.evidence_dir = evidence_dir
        self.site_id = site_id
        self._notify_cb = notify_cb
        self._audit = audit
        self._clip_recorder = clip_recorder
        self._by_key: dict[str, str] = {}   # 关联键 -> event_id
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()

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
               fps: float = 10.0) -> Event | None:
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
                        if k in ("track_id", "candidate", "reason")},
            )
            ev.detail["history"] = [{"stage": stage.value, "ts": ev.event_time}]
            if key:
                self._by_key[key] = ev.event_id
            self._attach_evidence(ev, frame, "new", fps)
            self.store.upsert(ev)
            self._publish(ev)
            return ev

        # 后续阶段：按关联键找既有事件
        event_id = self._by_key.get(key)
        ev = self.store.get(event_id) if event_id else None
        if ev is None:
            return None  # 没有对应的新建事件（例如重启后恢复），忽略
        ev.stage = stage
        ev.severity = hit.severity
        if "count" in p:
            ev.count = int(p["count"])
        if "peak" in p:
            ev.peak = int(p["peak"])
        elif "count" in p:
            ev.peak = max(ev.peak, int(p["count"]))
        if "reason" in p:
            ev.detail["reason"] = p["reason"]
        ev.detail.setdefault("history", []).append(
            {"stage": stage.value, "ts": iso_from_ts(hit.ts)})
        self._attach_evidence(ev, frame, stage.value, fps)
        if stage in (EventStage.RECOVERED, EventStage.CLOSED):
            self._by_key.pop(key, None)
        self.store.upsert(ev)
        self._publish(ev)
        return ev

    def _attach_evidence(self, ev: Event, frame, tag: str, fps: float) -> None:
        image = frame.image if frame is not None else None
        path, digest = save_snapshot(image, self.evidence_dir, ev.event_id, tag)
        if path:
            ev.evidence_ref = path
            ev.detail.setdefault("evidence", []).append(
                {"stage": tag, "kind": "snapshot", "path": path, "sha256": digest})
        if self._clip_recorder is not None and image is not None:
            self._clip_recorder.submit(ev.camera_id, ev.event_id, tag, fps,
                                       done_cb=self._on_clip_done)

    def _on_clip_done(self, event_id: str, tag: str, path: str,
                      digest: str, duration_s: float) -> None:
        ev = self.store.get(event_id)
        if ev is None:
            return
        ev.detail.setdefault("evidence", []).append({
            "stage": f"{tag}_clip", "kind": "clip", "path": path,
            "sha256": digest, "duration_s": duration_s,
        })
        self.store.upsert(ev)
        if self._audit is not None:
            self._audit.log("evidence", "clip_saved", event_id=event_id,
                            tag=tag, path=path, sha256=digest)

    # ---------------- 人工处置 ----------------

    def ack(self, event_id: str, by: str, note: str = "") -> Event:
        ev = self.store.get(event_id)
        if ev is None:
            raise KeyError(event_id)
        if ev.stage is EventStage.CLOSED:
            raise ValueError("event_already_closed")
        ev.stage = EventStage.CLOSED
        ev.ack_by = by
        ev.ack_note = note
        ev.detail.setdefault("history", []).append(
            {"stage": EventStage.CLOSED.value, "ts": ev.event_time, "by": by})
        self.store.upsert(ev)
        if self._audit is not None:
            self._audit.log(by, "event_ack", event_id=event_id, note=note)
        self._publish(ev)
        return ev
