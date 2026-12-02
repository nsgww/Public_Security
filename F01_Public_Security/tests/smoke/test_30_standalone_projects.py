"""Smoke 30: four complete standalone projects are present and isolated."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402


def main() -> None:
    expected = {
        "F01": ("F01_Public_Security", 18101, "cam-f01"),
        "F02": ("F02_Public_Security", 18102, "cam-f02"),
        "F03": ("F03_Public_Security", 18103, "cam-f03"),
        "F04": ("F04_Public_Security", 18104, "cam-f04"),
    }
    project_names = {item[0] for item in expected.values()}
    for scenario, (project_name, port, camera_id) in expected.items():
        if ROOT.name in project_names and ROOT.name != project_name:
            continue
        project = ROOT if ROOT.name == project_name else ROOT / project_name
        required = [
            project / "src" / "k3edge" / "app.py",
            project / "scripts" / "run_demo.py",
            project / "config" / "site.yaml",
            project / "start.sh",
            project / "README.md",
        ]
        for path in required:
            assert path.exists(), f"{scenario} missing {path}"
        site = load_site(str(project / "config" / "site.yaml"),
                         apply_overrides=False)
        assert len(site.cameras) == 1, scenario
        assert len(site.scenarios) == 1, scenario
        assert site.scenarios[0].scenario == scenario, scenario
        assert site.scenarios[0].camera_id == camera_id, scenario
        detector_path = Path(site.models["detector"]["path"])
        local_model = project / "models" / detector_path.name
        assert local_model.exists(), f"{scenario} missing model {local_model}"
        script = (project / "start.sh").read_text(encoding="utf-8")
        assert f"--port {port}" in script, scenario
        assert "--config config/site.yaml" in script, scenario
    print("standalone projects ok")


if __name__ == "__main__":
    main()
