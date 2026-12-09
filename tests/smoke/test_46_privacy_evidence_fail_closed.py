#!/usr/bin/env python3
"""跨 F01-F03 验证隐私证据查看和导出的 fail-closed 行为。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F02_Public_Security", "F03_Public_Security")

CHECK = r"""
import copy
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

from k3edge.api.server import _Handler

project = os.environ["PRIVACY_TEST_PROJECT"]

class Event:
    event_id = "evt"
    evidence_ref = ""

    def __init__(self, evidence):
        self.detail = {"evidence": evidence}

    def to_dict(self):
        return {
            "event_id": self.event_id,
            "evidence_ref": self.evidence_ref,
            "detail": copy.deepcopy(self.detail),
        }

class Store:
    def __init__(self, event):
        self.event = event

    def get(self, event_id):
        return self.event if event_id == self.event.event_id else None

class Audit:
    def log(self, *args, **kwargs):
        pass

def handler_for(root, event):
    handler = object.__new__(_Handler)
    handler.ctx = SimpleNamespace(
        manager=SimpleNamespace(evidence_dir=str(root)),
        store=Store(event),
        audit=Audit(),
    )
    handler._require_any_role = lambda: "operator"
    handler.errors = []
    handler._err = lambda code, message, status: handler.errors.append(
        (code, message, status))
    handler.responses = []
    handler.send_response = lambda status: handler.responses.append(status)
    handler.send_header = lambda *args: None
    handler.end_headers = lambda: None
    handler.wfile = io.BytesIO()
    return handler

with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    safe_path = root / "evt.safe.ppm"
    safe_path.write_bytes(b"P6\n1 1\n255\n\x00\x00\x00")
    safe = {
        "stage": "safe", "kind": "snapshot", "path": str(safe_path),
        "privacy_processed": True, "privacy_applied": False,
    }

    # 无检测区域仍是已执行隐私处理的安全证据，必须可导出且保留双标记。
    unsafe = {
        "stage": "unsafe", "kind": "snapshot", "path": str(safe_path),
        "privacy_processed": False, "privacy_applied": False,
    }
    event = Event([safe, unsafe])
    handler = handler_for(root, event)
    if project.startswith("F02"):
        handler._event_export("evt")
    else:
        handler._event_export("evt", {"reason": ["test"]})
    assert handler.responses == [200], (project, handler.errors)
    with zipfile.ZipFile(io.BytesIO(handler.wfile.getvalue())) as archive:
        metadata = json.loads(archive.read("event_metadata.json"))
    exported = metadata["evidence_files"]
    assert len(exported) == 1
    assert exported[0]["privacy_processed"] is True
    assert exported[0]["privacy_applied"] is False
    assert [item["stage"] for item in
            metadata["event"]["detail"]["evidence"]] == ["safe"]

    # 历史无标记和明确 false 都不得查看；没有安全证据时导出返回 409。
    for marker in ("missing", False):
        item = {
            "stage": "legacy", "kind": "snapshot", "path": str(safe_path),
        }
        if marker != "missing":
            item["privacy_processed"] = marker
        event = Event([item])
        handler = handler_for(root, event)
        handler._event_evidence("evt", {
            "stage": ["legacy"], "reason": ["test"]})
        assert handler.errors[-1] == (
            "E_PRIVACY_NOT_VERIFIED", "privacy_not_verified", 409)

        handler = handler_for(root, event)
        if project.startswith("F02"):
            handler._event_export("evt")
        else:
            handler._event_export("evt", {"reason": ["test"]})
        assert handler.errors[-1] == (
            "E_PRIVACY_NOT_VERIFIED", "privacy_not_verified", 409)
        assert not handler.responses

    # 磁盘孤儿会被发现用于诊断，但没有索引隐私标记，必须拒绝。
    orphan = root / "evt.orphan.ppm"
    orphan.write_bytes(b"P6\n1 1\n255\n\x00\x00\x00")
    handler = handler_for(root, Event([]))
    handler._event_evidence("evt", {
        "stage": ["orphan"], "reason": ["test"]})
    assert handler.errors[-1] == (
        "E_PRIVACY_NOT_VERIFIED", "privacy_not_verified", 409)

    assert _Handler._privacy_verified(safe)
    assert not _Handler._privacy_verified({"privacy_processed": 1})

    # F01 当前绑定的应用快照回调同样按证据索引和标记放行，且不限制场景。
    if project.startswith("F01"):
        from k3edge.app import EdgeApp
        app = object.__new__(EdgeApp)
        event = Event([safe])
        event.scenario = "F02"
        event.evidence_ref = str(safe_path)
        app.store = Store(event)
        app.manager = SimpleNamespace(evidence_dir=str(root))
        assert EdgeApp.event_snapshot_png(app, "evt").startswith(b"\x89PNG")

        event.detail["evidence"][0].pop("privacy_processed")
        try:
            EdgeApp.event_snapshot_png(app, "evt")
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("unverified app snapshot was disclosed")
"""


def main() -> None:
    for project in PROJECTS:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / project / "src")
        env["PRIVACY_TEST_PROJECT"] = project
        subprocess.run(
            [sys.executable, "-c", CHECK],
            cwd=str(ROOT / project), env=env, check=True, timeout=30)
    print("PASS: privacy evidence fail-closed in F01-F03")


if __name__ == "__main__":
    main()
