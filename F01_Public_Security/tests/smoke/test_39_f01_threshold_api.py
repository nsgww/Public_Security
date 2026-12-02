"""Smoke 39: F01 person-count thresholds are editable and persistent via API."""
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


class FakeSource:
    def __init__(self, camera):
        self.camera_id = camera.camera_id

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def open(self):
        return None

    def close(self):
        return None


def request(url: str, method: str = "GET", body: dict | None = None):
    headers = {"X-Token": "demo-admin-token"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="k3t39_") as tmp:
        config = Path(tmp) / "site.yaml"
        shutil.copyfile(ROOT / "config" / "site.yaml", config)
        app = EdgeApp(
            load_site(str(config)), data_dir=str(Path(tmp) / "data"),
            config_path=str(config), source_factory=FakeSource)
        server = ApiServer(app.api_context(str(config)), host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        try:
            status, result = request(
                f"{base}/api/thresholds?camera_id=cam-f01")
            assert status == 200 and result["ok"]
            original = result["data"]["thresholds"]
            assert original["warn_n"] == 8 and original["esc_n"] == 12
            assert original["queue_warn_n"] == 6

            status, result = request(
                f"{base}/api/thresholds?camera_id=cam-f01&scenario=F01",
                "PUT", {
                    "warn_n": 9, "esc_n": 14, "rec_n": 4,
                    "queue_warn_n": 7,
                    "warn_s": 4.5, "esc_s": 6,
                    "queue_warn_s": 3, "queue_esc_s": 8,
                })
            assert status == 200 and result["ok"], result
            assert result["data"]["thresholds"]["warn_n"] == 9
            assert result["data"]["thresholds"]["queue_warn_n"] == 7
            assert result["data"]["thresholds"]["warn_s"] == 4.5
            assert result["data"]["thresholds"]["esc_s"] == 6.0
            rule = next(rule for scenario, rule in app._pipes[0]["rules"]
                        if scenario.scenario == "F01")
            assert rule._watch_runtime[0]["core"].warn_n == 9
            assert rule._queue_runtime[0]["core"].warn_n == 7
            assert rule._watch_runtime[0]["core"].warn_s == 4.5
            assert rule._watch_runtime[0]["core"].esc_s == 6.0
            assert rule._queue_runtime[0]["core"].warn_s == 3.0
            assert rule._queue_runtime[0]["core"].esc_s == 8.0

            status, result = request(
                f"{base}/api/thresholds?camera_id=cam-f01", "PUT",
                {"warn_n": 15})
            assert status == 400 and result["error"]["code"] == "E_BAD_THRESHOLD"
        finally:
            server.stop()
            app.close()

        reloaded = EdgeApp(
            load_site(str(config)), data_dir=str(Path(tmp) / "data-reloaded"),
            config_path=str(config), source_factory=FakeSource)
        try:
            params = next(
                item.params for item in reloaded.site.scenarios
                if item.scenario == "F01")
            assert params["warn_n"] == 9 and params["queue_warn_n"] == 7
            assert params["warn_s"] == 4.5 and params["esc_s"] == 6.0
            assert params["queue_warn_s"] == 3.0
            assert params["queue_esc_s"] == 8.0
        finally:
            reloaded.close()
    print("f01 threshold api ok")


if __name__ == "__main__":
    main()
