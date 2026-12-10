"""通知外发：本地落盘 + 去重 + 恢复补传。

对应需求：断网时本地暂存、恢复后补传；按 (event_id, stage) 去重。
实现：每条通知先写 outbox/pending/<seq>_<eid8>_<stage>.json，
投递成功移到 sent/；webhook_url 为空时为"仅记录"模式，直接落 sent/。
控制类请求（信控）永不经过本模块（需求红线：控制不离线补发）。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

from ..domain import Event


class Outbox:
    def __init__(self, outbox_dir: str, webhook_url: str = "", timeout_s: float = 2.0,
                 audit=None):
        self.pending_dir = os.path.join(outbox_dir, "pending")
        self.sent_dir = os.path.join(outbox_dir, "sent")
        self._ensure_dirs()
        self.webhook_url = webhook_url
        self.timeout_s = timeout_s
        self._audit = audit
        self._seq = int(time.time() * 1000) % 10_000_000
        # 去重集合：pending + sent 中已存在的 (event_id, stage)
        self._seen: set[tuple[str, str]] = set()
        for d in (self.pending_dir, self.sent_dir):
            for name in os.listdir(d):
                if not name.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(d, name), encoding="utf-8") as f:
                        body = json.load(f)
                    self._seen.add((body.get("event_id", ""), body.get("stage", "")))
                except (OSError, json.JSONDecodeError):
                    continue

    # ---------------- 写入 ----------------

    def _ensure_dirs(self) -> None:
        os.makedirs(self.pending_dir, exist_ok=True)
        os.makedirs(self.sent_dir, exist_ok=True)

    def post(self, ev: Event) -> bool:
        """登记一条通知。重复 (event_id, stage) 直接丢弃，返回 False。"""
        self._ensure_dirs()
        key = (ev.event_id, ev.stage.value)
        if key in self._seen:
            return False
        self._seen.add(key)
        self._seq += 1
        name = f"{self._seq:08d}_{ev.event_id[:8]}_{ev.stage.value}.json"
        payload = {"event": ev.to_dict(), "queued_ts": time.time()}
        with open(os.path.join(self.pending_dir, name), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        return True

    # ---------------- 投递 ----------------

    def pending_count(self) -> int:
        self._ensure_dirs()
        return sum(1 for n in os.listdir(self.pending_dir) if n.endswith(".json"))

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
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                ok = 200 <= resp.status < 300
        except OSError:
            ok = False
        if ok and self._audit is not None:
            self._audit.log("notify", "delivered", file=os.path.basename(path))
        return ok
