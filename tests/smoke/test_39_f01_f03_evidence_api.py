#!/usr/bin/env python3
"""Verify F01/F03 evidence indexing and export sanitization helpers."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F03_Public_Security")

CHECK = r"""
import tempfile
from pathlib import Path
from types import SimpleNamespace

from k3edge.api.server import _Handler

with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    snapshot = root / "evt.new.ppm"
    clip = root / "evt.new.mp4"
    snapshot.write_bytes(b"P6\n1 1\n255\n\x00\x00\x00")
    clip.write_bytes(b"video")

    handler = object.__new__(_Handler)
    handler.ctx = SimpleNamespace(
        manager=SimpleNamespace(evidence_dir=str(root)))

    class Event:
        event_id = "evt"
        detail = {"evidence": [
            {"stage": "new", "kind": "snapshot", "path": str(snapshot),
             "privacy_processed": True, "privacy_applied": False},
            {"stage": "new_clip", "kind": "clip", "path": str(clip),
             "privacy_processed": True, "privacy_applied": True},
        ]}

    items = handler._event_evidence_items(Event())
    assert len(items) == 2, items
    assert all(handler._privacy_verified(item) for item in items)
    assert handler._evidence_path(items[0]) == snapshot.resolve()
    assert handler._evidence_path({"path": str(root.parent / "outside")}) is None

assert _Handler._export_source_uri(
    "rtsp://user:pass@camera.local:554/live?token=secret#x"
) == "rtsp://camera.local/live"
"""


def main() -> None:
    for project in PROJECTS:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / project / "src")
        subprocess.run(
            [sys.executable, "-c", CHECK],
            cwd=str(ROOT / project),
            env=env,
            check=True,
            timeout=20,
        )
    print("PASS: F01/F03 evidence indexing and URI sanitization")


if __name__ == "__main__":
    main()
