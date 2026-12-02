"""Smoke 25: config draft/validate/publish/rollback lifecycle."""
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiServer  # noqa: E402
from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.config.versions import version_dir  # noqa: E402


class FakeSource:
    def __init__(self, camera):
        self.camera_id = camera.camera_id

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def open(self):
        return None

    def close(self):
        return None


def _request(url: str, token: str, method: str = "GET", body=None):
    headers = {}
    if token:
        headers["X-Token"] = token
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, headers=headers, method=method, data=data)
    with urllib.request.urlopen(req, timeout=5) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def _expect_http_error(func, code):
    try:
        func()
    except urllib.error.HTTPError as exc:
        assert exc.code == code, exc.code
    else:
        raise AssertionError(f"HTTP {code} expected")


def main() -> None:
    os.environ["K3_CONFIG_UI_ENABLED"] = "1"
    with tempfile.TemporaryDirectory(prefix="k3t25_") as tmp:
        tmp_path = Path(tmp)
        config = tmp_path / "site.demo.yaml"
        shutil.copyfile(ROOT / "config" / "site.demo.yaml", config)
        app = EdgeApp(
            load_site(str(config)), data_dir=str(tmp_path / "data"),
            config_path=str(config),
            source_factory=lambda camera: FakeSource(camera))
        server = ApiServer(
            app.api_context(str(config)), host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        try:
            status, data = _request(f"{base}/api/config/draft", "demo-duty-token")
            assert status == 200 and data["data"]["exists"] is False, data
            assert data["data"]["payload"].get("cameras"), "无草稿时应返回完整当前配置"

            payload = yaml.safe_load(config.read_text(encoding="utf-8"))
            payload["scenarios"][0]["params"]["warn_n"] = 8
            status, data = _request(
                f"{base}/api/config/draft", "", "PUT",
                {"payload": payload})
            assert status == 200 and data["data"]["cameras"] == 4, data
            assert Path(config).with_suffix(".draft.yaml").exists()

            status, data = _request(
                f"{base}/api/config/publish", "", "POST", {})
            assert status == 200 and data["data"]["version"] == "cfg-v0001", data
            assert not Path(config).with_suffix(".draft.yaml").exists()

            yaml_text = config.read_text(encoding="utf-8")
            assert "warn_n: 8" in yaml_text
            version_file = version_dir(str(config)) / "cfg-v0001.yaml"
            assert version_file.exists()
            assert app.site.config_version == "cfg-v0001"
            assert app.gate.mode == "sim"
            f01_rule = next(rule for scenario, rule in app._pipes[0]["rules"]
                            if scenario.scenario == "F01")
            assert f01_rule.core.warn_n == 8

            status, data = _request(
                f"{base}/api/config/versions", "demo-duty-token")
            assert data["data"]["current_version"] == "cfg-v0001", data
            assert data["data"]["versions"][0]["version"] == "cfg-v0001", data

            status, data = _request(
                f"{base}/api/config/rollback", "demo-admin-token", "POST",
                {"version": "cfg-v0001"})
            assert status == 200 and data["data"]["version"] == "cfg-v0001", data
            assert "warn_n: 8" in config.read_text(encoding="utf-8")
            assert app.site.config_version == "cfg-v0001"

            status, data = _request(
                f"{base}/api/config/rollback", "", "POST",
                {"version": "cfg-v0001"})
            assert status == 200 and data["data"]["version"] == "cfg-v0001"
        finally:
            server.stop()
            app.close()
    print("config lifecycle ok")


if __name__ == "__main__":
    main()
