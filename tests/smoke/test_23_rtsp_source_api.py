"""Smoke 23: per-scene RTSP source API, persistence and hot replacement."""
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
from k3edge.config.sources import source_override_path  # noqa: E402


class FakeSource:
    def __init__(self, camera):
        self.camera_id = camera.camera_id
        self.uri = camera.uri
        self.source = camera.source
        self.closed = False
        self.opened = False

    def open(self):
        self.opened = True

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0,
                "source": self.source}

    def close(self):
        self.closed = True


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
    with tempfile.TemporaryDirectory(prefix="k3t23_") as tmp:
        tmp_path = Path(tmp)
        config = tmp_path / "site.demo.yaml"
        shutil.copyfile(ROOT / "config" / "site.demo.yaml", config)
        created = []

        def factory(camera):
            source = FakeSource(camera)
            created.append(source)
            return source

        app = EdgeApp(
            load_site(str(config)), data_dir=str(tmp_path / "data"),
            config_path=str(config), source_factory=factory)
        server = ApiServer(app.api_context(), host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        try:
            status, data = _request(
                f"{base}/api/sources", "demo-admin-token")
            assert status == 200 and len(data["data"]["sources"]) == 4, data

            try:
                _request(
                    f"{base}/api/sources?camera_id=cam-square&scenario=F01",
                    "demo-duty-token", "PUT",
                    {"uri": "rtsp://example/live"})
                raise AssertionError("duty role must not update source")
            except urllib.error.HTTPError as exc:
                assert exc.code == 401, exc.code

            try:
                _request(
                    f"{base}/api/sources?camera_id=cam-square&scenario=F01",
                    "demo-admin-token", "PUT",
                    {"uri": "http://example/not-rtsp"})
                raise AssertionError("non-RTSP URI must be rejected")
            except urllib.error.HTTPError as exc:
                assert exc.code == 400, exc.code

            uri = "rtsp://admin:pass@192.168.1.82:554/Streaming/Channels/101"
            status, data = _request(
                f"{base}/api/sources?camera_id=cam-square&scenario=F01",
                "demo-admin-token", "PUT",
                {"source": "rtsp", "uri": uri,
                 "width": 1280, "height": 720, "fps": 12})
            assert status == 200 and data["ok"], data
            row = data["data"]["sources"][0]
            assert row["uri"] == uri and row["fps"] == 12, row
            messy_uri = (
                "rtsp\\://admin:pass@192.168.1.82:554/Streaming/Channels/102"
                "rtsp\\://admin:pass@192.168.1.82:554/Streaming/Channels/102\\")
            status, data = _request(
                f"{base}/api/sources?camera_id=cam-gate&scenario=F02",
                "demo-admin-token", "PUT",
                {"source": "rtsp", "uri": messy_uri,
                 "width": 704, "height": 576, "fps": 10})
            clean_uri = (
                "rtsp://admin:pass@192.168.1.82:554/"
                "Streaming/Channels/102")
            assert data["data"]["sources"][0]["uri"] == clean_uri, data
            assert source_override_path(str(config)).exists()
            camera = app.site.camera("cam-square")
            assert camera.source == "rtsp" and camera.uri == uri
            pipe = next(item for item in app._pipes
                        if item["camera"].camera_id == "cam-square")
            assert isinstance(pipe["source"], FakeSource)
            assert pipe["source"].opened and pipe["source"].uri == uri
            assert created[0].closed

            reloaded = load_site(str(config))
            camera = reloaded.camera("cam-square")
            assert camera.source == "rtsp" and camera.uri == uri
            assert camera.width == 1280 and camera.height == 720
        finally:
            server.stop()
            app.close()
    print("rtsp source api ok")


if __name__ == "__main__":
    main()
