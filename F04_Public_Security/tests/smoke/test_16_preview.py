"""Smoke 16: latest-frame preview encoding and authenticated API."""
import json
import struct
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiContext, ApiServer  # noqa: E402
from k3edge.api.preview import PreviewStore, encode_bmp, encode_preview  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.events import EventManager, EventStore  # noqa: E402
from k3edge.platform import AuditLog, Auth  # noqa: E402
from k3edge.signal_link import SignalGate  # noqa: E402


def main() -> None:
    image = np.zeros((7, 9, 3), dtype=np.uint8)
    image[:, :, 0] = 255
    bmp = encode_bmp(image)
    assert bmp[:2] == b"BM"
    assert struct.unpack_from("<I", bmp, 2)[0] == len(bmp)
    assert struct.unpack_from("<I", bmp, 10)[0] == 54

    content_type, preview = encode_preview(image)
    assert content_type in ("image/jpeg", "image/bmp")
    assert preview[:2] == (b"\xff\xd8" if content_type == "image/jpeg" else b"BM")

    store = PreviewStore(max_fps=30.0)
    overlay_store = PreviewStore(max_fps=30.0)
    overlay_clients = {"count": 0}
    try:
        store.update("cam-1", image)
        overlay_image = np.zeros_like(image)
        overlay_image[:, :, 1] = 255
        overlay_store.update("cam-1", overlay_image)
        assert store.get("cam-1") == (content_type, preview)
        assert store.get("missing") is None
        store.update("cam-clear", image)
        assert store.get("cam-clear") is not None
        store.clear("cam-clear")
        assert store.get("cam-clear") is None
        cleared_stats = store.stats("cam-clear")
        assert cleared_stats["preview_fps"] == 0.0, cleared_stats
        assert cleared_stats["preview_frames_in"] == 0, cleared_stats
        assert cleared_stats["preview_frames_out"] == 0, cleared_stats

        raw = np.ascontiguousarray(image).tobytes()
        for _ in range(4):
            store.submit_raw("cam-async", raw, image.shape[1], image.shape[0])
            time.sleep(0.02)
        item = store.wait_next("cam-async", 0, timeout=2.0)
        assert item is not None and item["seq"] > 0
        assert item["payload"][:2] in (b"\xff\xd8", b"BM")
        stats = store.stats("cam-async")
        assert stats["preview_frames_in"] == 4, stats
        assert stats["preview_frames_out"] >= 1, stats
        assert stats["preview_encode_ms"] >= 0, stats
        assert stats["preview_source_age_ms"] >= 0, stats

        site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
        tmp = Path(tempfile.mkdtemp(prefix="k3t16_"))
        audit = AuditLog(str(tmp / "audit.jsonl"))
        events = EventStore(str(tmp / "events.db"))
        manager = EventManager(events, str(tmp / "evidence"), site.site_id)
        gate = SignalGate(site.signal, audit=audit)
        ctx = ApiContext(
            site=site, store=events, manager=manager, gate=gate,
            auth=Auth(site.tokens), audit=audit,
            health_snapshot=lambda: {"sources": []},
            preview_frame=store.get, preview_wait=store.wait_next,
            preview_overlay_frame=overlay_store.get,
            preview_overlay_wait=overlay_store.wait_next,
            preview_overlay_acquire=lambda camera_id: (
                overlay_clients.__setitem__(
                    "count", overlay_clients["count"] + 1)),
            preview_overlay_release=lambda camera_id: (
                overlay_clients.__setitem__(
                    "count", overlay_clients["count"] - 1)),
            detections_get=lambda camera_id: {
                "camera_id": camera_id, "width": 9, "height": 7,
                "detections": [{"class": "person", "label": "人员",
                                "confidence": 0.9,
                                "box": [0.1, 0.2, 0.3, 0.4]}],
                "age_ms": 50.0, "stale": False,
            })
        server = ApiServer(ctx, host="127.0.0.1", port=0)
        server.start()
        try:
            url = f"http://127.0.0.1:{server.port}/api/preview?camera_id=cam-1"
            req = urllib.request.Request(
                url, headers={"X-Token": "demo-duty-token"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                assert resp.headers["Content-Type"] == content_type
                assert resp.read() == preview
            stream = (
                f"http://127.0.0.1:{server.port}/api/preview/stream"
                "?camera_id=cam-1&token=demo-duty-token")
            with urllib.request.urlopen(stream, timeout=5) as resp:
                assert resp.headers["Content-Type"].startswith(
                    "multipart/x-mixed-replace")
                chunk = resp.read1(8192)
                assert b"--frame" in chunk
                assert b"X-Frame-Seq:" in chunk
                assert b"Content-Length:" in chunk
            overlay_url = (
                f"http://127.0.0.1:{server.port}/api/preview"
                "?camera_id=cam-1&overlay=1")
            req = urllib.request.Request(
                overlay_url, headers={"X-Token": "demo-duty-token"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.read() != preview
            assert overlay_clients["count"] == 0
            overlay_stream = (
                f"http://127.0.0.1:{server.port}/api/preview/stream"
                "?camera_id=cam-1&overlay=1&token=demo-duty-token")
            with urllib.request.urlopen(overlay_stream, timeout=5) as resp:
                assert resp.headers["Content-Type"].startswith(
                    "multipart/x-mixed-replace")
                chunk = resp.read1(8192)
                assert b"--frame" in chunk
            detect_url = (
                f"http://127.0.0.1:{server.port}/api/detections"
                "?camera_id=cam-1")
            req = urllib.request.Request(
                detect_url, headers={"X-Token": "demo-duty-token"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            assert body["ok"] is True
            assert body["data"]["detections"][0]["label"] == "人员"
            assert body["data"]["detections"][0]["box"] == [0.1, 0.2, 0.3, 0.4]
        finally:
            server.stop()
            events.close()
    finally:
        overlay_store.close()
        store.close()
    print("preview ok")


if __name__ == "__main__":
    main()
