"""Smoke 40: standalone projects carry the current shared source modules."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROJECTS = (
    "F01_Public_Security",
    "F02_Public_Security",
    "F03_Public_Security",
    "F04_Public_Security",
)

# Standalone projects intentionally extend the shared core for their own
# scenario APIs and evidence behavior. Remaining shared modules must match.
SCENARIO_SPECIFIC = {
    "F01_Public_Security": {
        "app.py",
        "domain.py",
        "api/server.py",
        "events/evidence.py",
        "events/manager.py",
        "events/store.py",
        "notify/outbox.py",
        "platform/health.py",
        "rules/scenarios/f01_gathering.py",
        "signal_link/gate.py",
    },
    "F02_Public_Security": {
        "app.py",
        "domain.py",
        "api/server.py",
        "events/clips.py",
        "events/manager.py",
        "events/store.py",
        "events/__init__.py",
        "notify/outbox.py",
        "perception/tracker.py",
        "platform/health.py",
        "rules/scenarios/f02_fence.py",
        "signal_link/gate.py",
    },
    "F03_Public_Security": {
        "app.py",
        "domain.py",
        "api/server.py",
        "events/manager.py",
        "events/store.py",
        "notify/outbox.py",
        "platform/health.py",
        "rules/scenarios/f03_school.py",
        "signal_link/gate.py",
    },
}


def main() -> None:
    master_root = ROOT / "src" / "k3edge"
    master_files = {
        path.relative_to(master_root).as_posix(): path
        for path in master_root.rglob("*.py")
        if "__pycache__" not in path.parts
    }
    for project_name in PROJECTS:
        project = ROOT / project_name
        if not project.exists():
            continue
        project_root = project / "src" / "k3edge"
        ignored = SCENARIO_SPECIFIC.get(project_name, set())
        for relative, master_path in master_files.items():
            if relative in ignored:
                continue
            target = project_root / relative
            assert target.exists(), f"{project_name} missing {relative}"
            assert target.read_bytes() == master_path.read_bytes(), (
                f"{project_name} source drift: {relative}")
    print("standalone source sync ok")


if __name__ == "__main__":
    main()
