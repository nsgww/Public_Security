"""Smoke 31: model override persistence and model switching API."""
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
from k3edge.config.model_overrides import save_model_override  # noqa: E402


class FakeSource:
    def __init__(self, camera):
        self.camera_id = camera.camera_id

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def open(self):
        return None

    def close(self):
        return None


def _request(url: str, token: str, method: str = "GET", body=None,
             timeout: float = 60):
    headers = {}
    if token:
        headers["X-Token"] = token
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url, headers=headers, method=method, data=data)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def main() -> None:
    local_model = ROOT / "models" / "yolov8n.q.onnx"
    model_path = (local_model if local_model.exists()
                  else Path("/var/lib/models/yolov8n.q.onnx"))
    with tempfile.TemporaryDirectory(prefix="k3t31_") as tmp:
        tmp_path = Path(tmp)
        config = tmp_path / "site.demo.yaml"
        shutil.copyfile(ROOT / "config" / "site.demo.yaml", config)

        override_path = str(tmp_path / "override-model.onnx")
        override_model = {
            "backend": "onnx",
            "path": override_path,
            "input_size": 640,
            "threads": 4,
            "conf": 0.21,
            "iou": 0.41,
        }
        save_model_override(
            str(config), "demo-site-01", override_model)
        reloaded = load_site(str(config))
        assert reloaded.models["detector"]["path"] == override_path
        assert reloaded.models["detector"]["conf"] == 0.21

        config.unlink()
        shutil.copyfile(ROOT / "config" / "site.demo.yaml", config)
        if not model_path.exists():
            print("model switch api skipped (board model not found)")
            return

        app = EdgeApp(
            load_site(str(config)), data_dir=str(tmp_path / "data"),
            config_path=str(config),
            source_factory=lambda camera: FakeSource(camera))
        server = ApiServer(app.api_context(str(config)),
                           host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        try:
            status, body = _request(
                f"{base}/api/models?camera_id=cam-square",
                "demo-duty-token")
            assert status == 200 and body["ok"], body
            assert body["data"]["camera_id"] == "cam-square"
            assert "available" in body["data"]

            status, body = _request(
                f"{base}/api/models?camera_id=cam-square",
                "", "PUT",
                {"path": str(model_path), "backend": "onnx",
                 "input_size": 640, "threads": 4,
                 "conf": 0.25, "iou": 0.45, "persist": True},
                timeout=120)
            assert status == 200 and body["ok"], body
            current = body["data"]["current"]
            assert current["path"] == str(model_path)
            assert current["model_version"] == model_path.name.lower()
            assert current["execution_provider"] in (
                "SpaceMITExecutionProvider", "CPUExecutionProvider")

            persisted = config.with_suffix(".models.json")
            assert persisted.exists()
            persisted_data = json.loads(persisted.read_text(encoding="utf-8"))
            assert persisted_data["detector"]["path"] == str(model_path)
            restarted = load_site(str(config))
            assert restarted.models["detector"]["path"] == str(model_path)
        finally:
            server.stop()
            app.close()
    print("model switch ok")


if __name__ == "__main__":
    main()
