#!/usr/bin/env python3
"""Static and authentication checks for the configuration workflow."""
from __future__ import annotations

import py_compile
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F02_Public_Security",
            "F03_Public_Security")
API_MARKERS = (
    "/api/config/import/preview",
    "/api/config/import/apply",
    "/api/config/copy",
    "/api/config/approvals",
    "/api/config/approval/submit",
    'tail[1] in ("approve", "reject")',
    "approval_id_required",
    "approvals.consume(",
    "data = publish(self.ctx.config_path, role)",
)
UI_MARKERS = (
    'id="config-import-file"',
    'id="config-camera-mapping"',
    'id="config-import-diff"',
    'id="config-import-apply"',
    'id="config-copy-source"',
    'id="config-copy-target"',
    'id="config-approval-list"',
    'id="config-approval-submit"',
    'id="config-approval-approve"',
    'id="config-approval-reject"',
    'id="config-publish-approval"',
    '"/api/config/import/preview"',
    '"/api/config/approvals"',
)


def child(project: str) -> None:
    sys.path.insert(0, str(ROOT / project / "src"))
    from k3edge.platform.auth import Auth, AuthError

    auth = Auth({
        "duty": "duty-token",
        "config": "config-token",
        "admin": "admin-token",
    })
    assert auth.role_of("config-token") == "config"
    assert auth.require("admin-token", "admin") == "admin"
    try:
        auth.role_of("not-a-token")
        raise AssertionError("invalid token accepted")
    except AuthError as exc:
        assert str(exc) == "invalid_token"
    try:
        auth.require("config-token", "admin")
        raise AssertionError("config role received admin permission")
    except AuthError as exc:
        assert str(exc) == "forbidden"


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child(sys.argv[2])
        return
    for project in PROJECTS:
        base = ROOT / project / "src/k3edge"
        server = base / "api/server.py"
        auth = base / "platform/auth.py"
        ui = base / "api/web/index.html"
        server_text = server.read_text(encoding="utf-8")
        ui_text = ui.read_text(encoding="utf-8")
        for marker in API_MARKERS:
            assert marker in server_text, f"{project}: missing API {marker}"
        assert 'body.get("payload")' not in server_text[
            server_text.index('if action == "publish":'):
            server_text.index('else:', server_text.index(
                'if action == "publish":'))]
        for marker in UI_MARKERS:
            assert marker in ui_text, f"{project}: missing UI {marker}"
        py_compile.compile(str(server), doraise=True)
        py_compile.compile(str(auth), doraise=True)
        subprocess.run(
            [sys.executable, __file__, "--child", project],
            cwd=ROOT, check=True, timeout=15)
    print("PASS: config workflow API/WebUI/auth in F01-F03")


if __name__ == "__main__":
    main()
