"""Smoke 24: offline video upload accepts bytes and saves to upload dir."""
import json
import io
import urllib.parse
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.config.sources import video_upload_dir  # noqa: E402
from k3edge.api import ApiServer  # noqa: E402
from k3edge.app import EdgeApp  # noqa: E402


class FakeSource:
    def __init__(self, camera):
        self.camera_id = camera.camera_id

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def close(self):
        return None


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="k3t24_") as tmp:
        app = EdgeApp(
            load_site(str(ROOT / "config" / "site.demo.yaml"),
                      apply_overrides=False),
            data_dir=tmp, config_path=str(ROOT / "config" / "site.demo.yaml"),
            source_factory=lambda camera: FakeSource(camera))
        server = ApiServer(app.api_context(), host="127.0.0.1", port=0)
        server.start()
        try:
            payload = b"demo-video-bytes"
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.port}/api/sources/upload",
                data=payload, method="POST",
                headers={"X-Token": "demo-admin-token",
                         "X-Filename": urllib.parse.quote("测试视频.mp4")})
            with urllib.request.urlopen(request, timeout=5) as response:
                body = json.loads(response.read().decode("utf-8"))
            assert body["ok"], body
            target = Path(body["data"]["path"])
            assert target.name.endswith("测试视频.mp4")
            assert target.stat().st_size == len(payload)
            assert body["data"]["bytes"] == len(payload)
        finally:
            server.stop()
            app.close()
    print("video upload ok")


if __name__ == "__main__":
    main()
