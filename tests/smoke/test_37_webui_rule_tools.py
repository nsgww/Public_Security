#!/usr/bin/env python3
"""Verify the standalone WebUIs expose the new rule-management controls."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROJECTS = (
    "F01_Public_Security",
    "F02_Public_Security",
    "F03_Public_Security",
)
COMMON_MARKERS = (
    'id="config-toggle"',
    'id="rule-tools-toggle"',
    'id="rule-tools-panel"',
    'id="template-select"',
    'id="template-apply"',
    'id="replay-file"',
    'id="replay-start"',
    '"/api/templates"',
    '"/api/replay/run"',
    '"/api/sources/upload"',
    'get("config") !== "0"',
)
F03_MARKERS = (
    'id="calendar-timezone"',
    'id="calendar-workdays"',
    'id="calendar-periods"',
    'id="calendar-overrides"',
    'id="calendar-save"',
    '"/api/f03/calendar?camera_id="',
)
EVIDENCE_MARKERS = (
    'data-event-action="evidence"',
    'data-event-action="export"',
    '"/evidence?stage="',
    '"/export?reason="',
    "查看录像",
    "导出证据",
)


def main() -> None:
    node = shutil.which("node")
    for project in PROJECTS:
        path = ROOT / project / "src/k3edge/api/web/index.html"
        content = path.read_text(encoding="utf-8")
        for marker in COMMON_MARKERS:
            assert marker in content, f"{project}: missing {marker}"
        if project == "F03_Public_Security":
            for marker in F03_MARKERS:
                assert marker in content, f"{project}: missing {marker}"
        if project in ("F01_Public_Security", "F03_Public_Security"):
            for marker in EVIDENCE_MARKERS:
                assert marker in content, f"{project}: missing {marker}"
            server = (
                ROOT / project / "src/k3edge/api/server.py"
            ).read_text(encoding="utf-8")
            for marker in (
                    "E_REASON_REQUIRED", "evidence_view",
                    "evidence_export", "event_metadata.json"):
                assert marker in server, f"{project}: missing backend {marker}"
        if node:
            script = content.rsplit("<script>", 1)[1].split("</script>", 1)[0]
            with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".js", encoding="utf-8",
                    delete=False) as handle:
                handle.write(script)
                script_path = Path(handle.name)
            try:
                subprocess.run(
                    [node, "--check", str(script_path)],
                    check=True, timeout=10)
            finally:
                script_path.unlink(missing_ok=True)
    print("PASS: WebUI config/template/replay/calendar controls")


if __name__ == "__main__":
    main()
