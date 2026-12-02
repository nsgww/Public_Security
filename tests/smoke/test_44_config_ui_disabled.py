"""Smoke 44: system config UI/API is gated off by default but restorable."""
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiServer  # noqa: E402
from k3edge.api.server import _config_ui_enabled  # noqa: E402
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


def _request(url: str):
    request = urllib.request.Request(url, headers={"X-Token": "demo-duty-token"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="k3t44_") as tmp:
        tmp_path = Path(tmp)
        config = tmp_path / "site.demo.yaml"
        shutil.copyfile(ROOT / "config" / "site.demo.yaml", config)
        app = EdgeApp(
            load_site(str(config)), data_dir=str(tmp_path / "data"),
            config_path=str(config),
            source_factory=lambda camera: FakeSource(camera))
        server = ApiServer(app.api_context(str(config)), host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        try:
            os.environ.pop("K3_CONFIG_UI_ENABLED", None)
            assert not _config_ui_enabled()
            for path in ("/api/config", "/api/config/draft", "/api/config/versions"):
                try:
                    _request(f"{base}{path}")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 404, (path, exc.code)
                else:
                    raise AssertionError(f"{path} should be disabled")

            os.environ["K3_CONFIG_UI_ENABLED"] = "1"
            assert _config_ui_enabled()
            for path in ("/api/config", "/api/config/draft", "/api/config/versions"):
                status, body = _request(f"{base}{path}")
                assert status == 200 and body.get("ok"), (path, body)
        finally:
            os.environ.pop("K3_CONFIG_UI_ENABLED", None)
            server.stop()
            app.close()

    print("config ui disabled by default ok")


if __name__ == "__main__":
    main()
