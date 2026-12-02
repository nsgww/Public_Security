"""Smoke 27: RTSP template binds four independent cameras and rule params match."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.rtsp.yaml"),
                     apply_overrides=False)
    assert len(site.cameras) == 4
    camera_ids = [camera.camera_id for camera in site.cameras]
    assert camera_ids == ["cam-f01", "cam-f02", "cam-f03", "cam-f04"]
    scenario_cameras = {item.scenario: item.camera_id
                        for item in site.scenarios}
    assert scenario_cameras == {
        "F01": "cam-f01", "F02": "cam-f02",
        "F03": "cam-f03", "F04": "cam-f04"}

    f03 = next(item for item in site.scenarios if item.scenario == "F03")
    assert f03.zone_by_category("waiting") is not None
    assert f03.zone_by_category("zebra") is not None
    assert f03.zone_by_category("vehicle_lane") is not None
    assert f03.zone_by_category("stop_line") is not None
    rule03 = build_rule(f03)
    assert rule03.req_n == 1 and rule03.req_s == 2.0
    assert rule03.ttl_ms == 8000
    assert rule03.junction_id == "jct-demo"
    assert rule03.approach_id == "ped"

    f04 = next(item for item in site.scenarios if item.scenario == "F04")
    assert f04.zone_by_category("approach") is not None
    rule04 = build_rule(f04)
    assert rule04.junction_id == "jct-demo"
    assert rule04.approach_id == "east"
    assert rule04.ttl_ms == 8000
    assert rule04.confirm_s == 2.0 and rule04.clear_s == 3.0
    print("rtsp scenarios ok")


if __name__ == "__main__":
    main()
