"""证据留存与磁盘水位策略。

需求（§9.4）：磁盘达到低水位时告警，按策略清理到期且未锁定的数据，
保留事件索引，并标记写入失败。本模块只做"清理到期未锁定证据文件"，
不删除事件索引；锁定（事件未结案）的证据不清理。
"""
from __future__ import annotations

import os
import time

from ..domain import EventStage


def _locked_event_ids(store) -> set[str]:
    """未结案事件（NEW/ESCALATED/RECOVERED）的证据视为锁定，不参与清理。"""
    return {ev.event_id for ev in store.all_events()
            if ev.stage in (EventStage.NEW, EventStage.ESCALATED,
                            EventStage.RECOVERED)}


def cleanup_evidence(evidence_dir: str, store, retention_days: float,
                     audit=None) -> dict:
    """删除 mtime 早于 retention_days 且不属于锁定事件的证据文件。"""
    if retention_days <= 0 or not os.path.isdir(evidence_dir):
        return {"removed": 0, "bytes": 0}
    locked = _locked_event_ids(store)
    cutoff = time.time() - retention_days * 86400.0
    removed, freed = 0, 0
    for name in os.listdir(evidence_dir):
        path = os.path.join(evidence_dir, name)
        if not os.path.isfile(path):
            continue
        event_id = name.split(".", 1)[0]
        if event_id in locked:
            continue
        try:
            if os.path.getmtime(path) >= cutoff:
                continue
            size = os.path.getsize(path)
            os.unlink(path)
            removed += 1
            freed += size
        except OSError:
            continue
    if audit is not None and removed:
        audit.log("storage", "evidence_cleanup", removed=removed,
                  bytes_freed=freed, retention_days=retention_days)
    return {"removed": removed, "bytes": freed}
