#!/usr/bin/env python3
"""Verify all standalone WebUIs expose ONVIF, dual-stream and asset tools."""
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
MARKERS = (
    'id="onvif-discover"',
    'id="onvif-endpoint"',
    'id="source-username"',
    'id="source-password" type="password"',
    'id="onvif-probe"',
    'id="onvif-inference-profile"',
    'id="onvif-record-profile"',
    'id="source-record-uri"',
    'id="source-record-width"',
    'id="source-record-height"',
    'id="source-record-fps"',
    'id="asset-installation-height"',
    'id="asset-orientation"',
    'id="asset-field-of-view"',
    'id="asset-occlusion"',
    'id="asset-permissions"',
    'id="asset-night-available"',
    'id="asset-vendor"',
    'id="asset-model"',
    'id="asset-serial-number"',
    'id="asset-maintenance"',
    'id="asset-save"',
    '"/api/onvif/discover"',
    '"/api/onvif/probe"',
    '"/api/cameras?camera_id="',
    "payload.inference_stream",
    "payload.record_stream",
    "payload.username",
    "payload.password",
    "payload.asset",
    "sourcePassword.value = \"\"",
    "bitrate_kbps",
    "input_width",
    "input_height",
    "input_fps",
    "stream_alignment",
    "quality.overexposed && quality.overexposed.state",
    "quality.underexposed && quality.underexposed.state",
    "quality.blurred && quality.blurred.state",
    "quality.covered && quality.covered.state",
)


def main() -> None:
    node = shutil.which("node")
    for project in PROJECTS:
        path = ROOT / project / "src/k3edge/api/web/index.html"
        content = path.read_text(encoding="utf-8")
        for marker in MARKERS:
            assert marker in content, f"{project}: missing {marker}"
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
    print("PASS: ONVIF/dual-stream/camera-asset WebUI controls")


if __name__ == "__main__":
    main()
