"""通知外发：本地落盘 + 去重 + 恢复补传。

对应需求：断网时本地暂存、恢复后补传；按 (event_id, status_version) 去重。
实现：每条通知先写 outbox/pending/<seq>_<eid8>_<stage>_v<version>.json，
投递成功移到 sent/；webhook_url 为空时为"仅记录"模式，直接落 sent/。
控制类请求（信控）永不经过本模块（需求红线：控制不离线补发）。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from functools import wraps
import urllib.request

from ..domain import Event


def _locked(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped


class Outbox:
    def __init__(self, outbox_dir: str, webhook_url: str = "", timeout_s: float = 2.0,
                 audit=None):
        self.pending_dir = os.path.join(outbox_dir, "pending")
        self.sent_dir = os.path.join(outbox_dir, "sent")
        self._ensure_dirs()
        self.webhook_url = webhook_url
        self.timeout_s = timeout_s
        self._audit = audit
        self._lock = threading.RLock()
        self._retry_stop = threading.Event()
        self._retry_thread = None
        self._seq = int(time.time() * 1000) % 10_000_000
        # 去重集合：pending + sent 中已存在的 (event_id, status_version)
        self._seen: set[tuple[str, int]] = set()
        for d in (self.pending_dir, self.sent_dir):
            for name in os.listdir(d):
                if not name.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(d, name), encoding="utf-8") as f:
                        body = json.load(f)
                    if not isinstance(body, dict):
                        continue
                    event = body.get("event", body)
                    if not isinstance(event, dict):
                        continue
                    event_id = str(event.get("event_id", ""))
                    version = event.get("status_version")
                    if version is None:
                        legacy_versions = {
                            "new": 1, "escalated": 2,
                            "recovered": 3, "closed": 4,
                        }
                        version = legacy_versions.get(event.get("stage", ""), 1)
                    if event_id:
                        self._seen.add((event_id, int(version)))
                except (OSError, json.JSONDecodeError, TypeError, ValueError):
                    continue

    # ---------------- 写入 ----------------

    def _ensure_dirs(self) -> None:
        os.makedirs(self.pending_dir, exist_ok=True)
        os.makedirs(self.sent_dir, exist_ok=True)

    @_locked
    def post(self, ev: Event) -> bool:
        """登记一条通知。重复 (event_id, status_version) 直接丢弃。"""
        self._ensure_dirs()
        key = (ev.event_id, int(ev.status_version))
        if key in self._seen:
            return False
        self._seq += 1
        name = (
            f"{self._seq:08d}_{ev.event_id[:8]}_{ev.stage.value}"
            f"_v{ev.status_version}.json")
        payload = {"event": ev.to_dict(), "queued_ts": time.time()}
        fd, tmp_path = tempfile.mkstemp(
            prefix=".pending-", suffix=".tmp", dir=self.pending_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_path, os.path.join(self.pending_dir, name))
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        self._seen.add(key)
        return True

    @_locked
    def reconcile_events(self, events) -> int:
        """Queue current event versions missing after a DB/outbox crash gap."""
        recovered = 0
        for event in events:
            if self.post(event):
                recovered += 1
        if recovered and self._audit is not None:
            self._audit.log(
                "notify", "startup_reconciled",
                recovered_count=recovered)
        return recovered

    # ---------------- 投递 ----------------

    @_locked
    def pending_count(self) -> int:
        self._ensure_dirs()
        return sum(1 for n in os.listdir(self.pending_dir) if n.endswith(".json"))

    def start_retry(self, interval_s: float = 5.0) -> None:
        with self._lock:
            if self._retry_thread is not None and self._retry_thread.is_alive():
                return
            self._retry_stop.clear()
            self._retry_thread = threading.Thread(
                target=self._retry_loop,
                args=(max(0.1, float(interval_s)),),
                name="k3-notify-outbox", daemon=True)
            self._retry_thread.start()

    def close(self) -> None:
        self._retry_stop.set()
        thread = self._retry_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(1.0, self.timeout_s + 0.5))
        self._retry_thread = None

    def _retry_loop(self, interval_s: float) -> None:
        backoff = interval_s
        while not self._retry_stop.is_set():
            delivered = self.flush()
            pending = self.pending_count()
            if pending and delivered == 0:
                backoff = min(max(interval_s, backoff * 2.0), 60.0)
            else:
                backoff = interval_s
            self._retry_stop.wait(backoff)

    @_locked
    def snapshot(self) -> dict:
        self._ensure_dirs()
        now = time.time()
        queued_times = []
        pending = [
            name for name in os.listdir(self.pending_dir)
            if name.endswith(".json")
        ]
        for name in pending:
            try:
                with open(os.path.join(self.pending_dir, name),
                          encoding="utf-8") as stream:
                    queued_ts = float(json.load(stream).get("queued_ts", now))
                queued_times.append(queued_ts)
            except (OSError, ValueError, TypeError):
                continue
        oldest_age = (
            round(max(0.0, now - min(queued_times)), 1)
            if queued_times else None)
        return {
            "pending_count": len(pending),
            "pending_oldest_age_s": oldest_age,
            "webhook_configured": bool(self.webhook_url),
            "delivery_mode": "webhook" if self.webhook_url else "record_only",
        }

    @_locked
    def records_for_event(self, event_id: str, limit: int = 50) -> list[dict]:
        self._ensure_dirs()
        records = []
        for directory, status in ((self.pending_dir, "pending"),
                                  (self.sent_dir, "sent")):
            for name in sorted(os.listdir(directory)):
                if not name.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(directory, name),
                              encoding="utf-8") as stream:
                        payload = json.load(stream)
                except (OSError, ValueError):
                    continue
                event = payload.get("event", {})
                if event.get("event_id") != event_id:
                    continue
                records.append({
                    "file": name,
                    "status": status,
                    "stage": event.get("stage", ""),
                    "status_version": event.get("status_version", 1),
                    "queued_ts": payload.get("queued_ts"),
                })
        records.sort(key=lambda item: (item.get("queued_ts") or 0,
                                       item.get("file", "")))
        return records[-max(1, int(limit)):]

    @_locked
    def flush(self) -> int:
        """尝试投递全部积压。返回成功条数。webhook 为空 = 仅记录模式。"""
        self._ensure_dirs()
        delivered = 0
        for name in sorted(os.listdir(self.pending_dir)):
            if not name.endswith(".json"):
                continue
            src = os.path.join(self.pending_dir, name)
            if self._deliver(src):
                os.replace(src, os.path.join(self.sent_dir, name))
                delivered += 1
            else:
                break  # 外发失败：保序，等下次 flush
        return delivered

    def _deliver(self, path: str) -> bool:
        if not self.webhook_url:
            return True  # 仅记录模式：落 sent/ 即视为送达
        try:
            with open(path, "rb") as f:
                body = f.read()
            req = urllib.request.Request(
                self.webhook_url, data=body,
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": self._idempotency_key(body),
                }, method="POST")
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                ok = 200 <= resp.status < 300
        except OSError:
            ok = False
        if ok and self._audit is not None:
            self._audit.log("notify", "delivered", file=os.path.basename(path))
        return ok

    @staticmethod
    def _idempotency_key(body: bytes) -> str:
        try:
            payload = json.loads(body.decode("utf-8"))
            event = payload.get("event", payload)
            event_id = str(event.get("event_id", ""))
            version = int(event.get("status_version", 1))
            if event_id:
                return f"{event_id}:{version}"
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError,
                TypeError, ValueError):
            pass
        return "invalid-notification"
