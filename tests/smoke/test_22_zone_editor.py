"""Smoke 22: authenticated zone read/write, persistence and hot reload."""
import json
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiServer  # noqa: E402
from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.config.zones import zone_override_path  # noqa: E402


class FakeSource:
    def __init__(self, camera_id):
        self.camera_id = camera_id

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def close(self):
        return None


def _request(url: str, token: str, method: str = "GET", body=None):
    headers = {"X-Token": token}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, headers=headers, method=method, data=data)
    with urllib.request.urlopen(req, timeout=5) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="k3t22_") as tmp:
        tmp_path = Path(tmp)
        config = tmp_path / "site.demo.yaml"
        shutil.copyfile(ROOT / "config" / "site.demo.yaml", config)
        app = EdgeApp(
            load_site(str(config)), data_dir=str(tmp_path / "data"),
            config_path=str(config),
            source_factory=lambda cam: FakeSource(cam.camera_id))
        server = ApiServer(app.api_context(), host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        try:
            status, data = _request(
                f"{base}/api/zones?camera_id=cam-square", "demo-duty-token")
            assert status == 200 and data["ok"], data
            scenario = data["data"]["scenarios"][0]
            assert scenario["scenario"] == "F01", scenario
            zones = scenario["zones"]
            zones[0]["kind"] = "rect"
            zones[0]["points"] = [
                [0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]]
            zones[0]["attrs"]["label"] = "人员聚集区"
            zones[0]["attrs"]["category"] = "watch"
            zones.append({
                "zone_id": "watch-2", "kind": "rect",
                "points": [[0.2, 0.3], [0.8, 0.3],
                           [0.8, 0.8], [0.2, 0.8]],
                "attrs": {"label": "第二监测区", "category": "watch"}})
            f02_zones = [
                {"zone_id": "东侧区域", "kind": "polygon",
                 "points": [[0.05, 0.25], [0.42, 0.25],
                            [0.42, 0.75], [0.05, 0.75]],
                 "attrs": {"label": "A 侧", "category": "side_a"}},
                {"zone_id": "中央护栏", "kind": "band",
                 "points": [[0.44, 0.25], [0.56, 0.25],
                            [0.56, 0.75], [0.44, 0.75]],
                 "attrs": {"label": "护栏带", "category": "fence_band"}},
                {"zone_id": "西侧区域", "kind": "polygon",
                 "points": [[0.58, 0.25], [0.95, 0.25],
                            [0.95, 0.75], [0.58, 0.75]],
                 "attrs": {"label": "B 侧", "category": "side_b"}},
                {"zone_id": "合法开口", "kind": "polygon",
                 "points": [[0.40, 0.0], [0.60, 0.0],
                            [0.60, 0.18], [0.40, 0.18]],
                 "attrs": {"label": "开口", "category": "opening",
                           "opening": True}},
            ]
            status, _ = _request(
                f"{base}/api/zones?camera_id=cam-gate&scenario=F02",
                "demo-admin-token", "PUT", {"zones": f02_zones})
            assert status == 200, "Chinese zone ids must be accepted"

            try:
                _request(
                    f"{base}/api/zones?camera_id=cam-square&scenario=F01",
                    "demo-duty-token", "PUT", {"zones": zones})
                raise AssertionError("duty role must not update zones")
            except urllib.error.HTTPError as exc:
                assert exc.code == 401, exc.code

            status, saved = _request(
                f"{base}/api/zones?camera_id=cam-square&scenario=F01",
                "demo-admin-token", "PUT", {"zones": zones})
            assert status == 200 and saved["ok"], saved
            override = zone_override_path(str(config))
            assert override.exists(), override
            persisted = json.loads(override.read_text(encoding="utf-8"))
            assert persisted["scenarios"]["F01"]["zones"][0]["points"][0] == [
                0.1, 0.2]
            assert persisted["scenarios"]["F01"]["zones"][0]["attrs"]["label"] == \
                "人员聚集区"
            assert len(persisted["scenarios"]["F01"]["zones"]) == 3

            reloaded = load_site(str(config))
            f01 = next(item for item in reloaded.scenarios
                       if item.scenario == "F01")
            assert f01.zones[0].points[0] == [0.1, 0.2]
            assert f01.zones[0].kind == "rect"
            assert f01.zones[0].attrs["label"] == "人员聚集区"
            pipe = next(item for item in app._pipes
                        if item["camera"].camera_id == "cam-square")
            rule = next(rule for scenario, rule in pipe["rules"]
                        if scenario.scenario == "F01")
            assert rule.watch[0].points[0] == [0.1, 0.2]
            assert rule.watch[0].kind == "rect"
            assert len(rule.watch) == 2
            pipe = next(item for item in app._pipes
                        if item["camera"].camera_id == "cam-gate")
            rule = next(rule for scenario, rule in pipe["rules"]
                        if scenario.scenario == "F02")
            assert rule.side_a.zone_id == "东侧区域"
            assert rule.band.zone_id == "中央护栏"
            assert rule.side_b.zone_id == "西侧区域"
        finally:
            server.stop()
            app.close()
    print("zone editor ok")


if __name__ == "__main__":
    main()
