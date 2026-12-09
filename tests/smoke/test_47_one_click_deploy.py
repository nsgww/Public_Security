#!/usr/bin/env python3
"""Static contract for the shared virtualenv one-click deployment."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    deploy = (ROOT / "deploy/one_click_deploy.sh").read_text(encoding="utf-8")
    unit = (ROOT / "deploy/systemd/public-security@.service").read_text(
        encoding="utf-8")
    requirements = (
        ROOT / "deploy/requirements-runtime.txt").read_text(encoding="utf-8")

    for marker in (
        "set -euo pipefail",
        "python3",
        "--system-site-packages",
        "requirements-runtime.txt",
        "wheelhouse",
        "onnxruntime",
        "spacemit_ort",
        "install_services.sh",
        "--recreate",
        "--no-start",
    ):
        assert marker in deploy, f"one-click deploy missing {marker}"
    assert "K3_PYTHON=/opt/Public_Security/.venv/bin/python" in unit
    assert "numpy" in requirements and "PyYAML" in requirements

    for project in ("F01", "F02", "F03", "F04"):
        start = (ROOT / f"{project}_Public_Security/start.sh").read_text(
            encoding="utf-8")
        assert 'DEFAULT_PYTHON="$ROOT/../.venv/bin/python"' in start, project
        assert '"$PYTHON_BIN" -u scripts/run_demo.py' in start, project

    print("PASS: one-click shared virtualenv deployment")


if __name__ == "__main__":
    main()
