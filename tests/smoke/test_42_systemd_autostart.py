"""Smoke 42: F01-F03 systemd units and deploy wiring."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
UNIT = ROOT / "deploy" / "systemd" / "public-security@.service"
INSTALLER = ROOT / "deploy" / "install_services.sh"

PORTS = {"F01": 18101, "F02": 18102, "F03": 18103}


def main() -> None:
    for path in (UNIT, INSTALLER):
        assert path.is_file(), f"missing {path.relative_to(ROOT)}"

    unit = UNIT.read_text(encoding="utf-8")
    for key in ("ExecStart=", "Restart=always",
                "User=bianbu", "WorkingDirectory=/opt/Public_Security/%i_Public_Security"):
        assert key in unit, f"unit missing {key}"
    assert "ExecStartPre=" not in unit, "unit should not run a pre-start step"
    assert "start.sh run" in unit, "unit must reuse start.sh run"

    installer = INSTALLER.read_text(encoding="utf-8")
    for key in ("systemctl enable", "daemon-reload", "/api/health", "stop_legacy"):
        assert key in installer, f"installer missing {key}"

    for scenario, port in PORTS.items():
        project = ROOT / f"{scenario}_Public_Security"
        start = (project / "start.sh").read_text(encoding="utf-8")
        assert f"--port {port}" in start, f"{scenario} port drift"
        assert f"public-security@{scenario}.service" in start, (
            f"{scenario} start.sh must refuse to run under systemd")
        assert (project / "config" / "site.yaml").is_file(), (
            f"{scenario} config missing")

    board = (ROOT / "tools" / "board.py").read_text(encoding="utf-8")
    assert '"deploy"' in board, "board.py deploy must ship deploy/"

    print("systemd autostart ok")


if __name__ == "__main__":
    main()
