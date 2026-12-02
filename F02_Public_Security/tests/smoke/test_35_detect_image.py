"""冒烟 35：上传图片检测接口 /api/detect/image + 模型切换接口。"""
import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiContext, ApiServer  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.events import EventManager, EventStore  # noqa: E402
from k3edge.perception.detector import BlobDetector  # noqa: E402
from k3edge.platform import AuditLog, Auth  # noqa: E402
from k3edge.signal_link import SignalGate  # noqa: E402


def _post(url, data: bytes, content_type: str = "image/jpeg"):
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": content_type, "X-Filename": "t.jpg"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"),
                     apply_overrides=False)
    tmp = Path(tempfile.mkdtemp(prefix="k3t35_"))
    audit = AuditLog(str(tmp / "audit.jsonl"))
    store = EventStore(str(tmp / "events.db"))
    detector = BlobDetector()

    def image_detect(data: bytes, filename: str = "") -> dict:
        import cv2
        img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8),
                           cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("不支持的图片格式或图片已损坏")
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        h, w = img.shape[:2]
        dets = detector.detect(img)
        return {
            "filename": filename, "width": int(w), "height": int(h),
            "model_version": detector.model_version,
            "detections": [
                {"class": d.cls.value, "label": d.cls.value,
                 "confidence": round(float(d.conf), 4),
                 "box": [round(d.x, 4), round(d.y, 4),
                         round(d.w, 4), round(d.h, 4)]}
                for d in dets
            ],
        }

    mgr = EventManager(store, str(tmp / "evidence"), site.site_id, audit=audit)
    gate = SignalGate(site.signal, audit=audit)
    ctx = ApiContext(site=site, store=store, manager=mgr, gate=gate,
                     auth=Auth(site.tokens), audit=audit,
                     health_snapshot=lambda: {"device": {}},
                     config_path="config/site.demo.yaml",
                     image_detect=image_detect)
    server = ApiServer(ctx, host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.port}"

    import cv2
    img = np.zeros((120, 160, 3), dtype=np.uint8)
    img[40:80, 60:100] = 230
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    jpg = buf.tobytes()

    # 1) 正常检测
    code, body = _post(f"{base}/api/detect/image", jpg)
    assert code == 200 and body["ok"], body
    assert body["data"]["width"] == 160 and body["data"]["height"] == 120
    assert isinstance(body["data"]["detections"], list)

    # 2) 非法图片 → 400 E_BAD_IMAGE
    code, body = _post(f"{base}/api/detect/image", b"not-an-image")
    assert code == 400 and body["error"]["code"] == "E_BAD_IMAGE", body

    # 3) 空体 → 400
    code, body = _post(f"{base}/api/detect/image", b"")
    assert code == 400

    # 4) 未注入 image_detect → 404
    ctx2 = ApiContext(site=site, store=store, manager=mgr, gate=gate,
                      auth=Auth(site.tokens), audit=audit,
                      health_snapshot=lambda: {"device": {}},
                      config_path="config/site.demo.yaml")
    server2 = ApiServer(ctx2, host="127.0.0.1", port=0)
    server2.start()
    code, body = _post(
        f"http://127.0.0.1:{server2.port}/api/detect/image", jpg)
    assert code == 404 and body["error"]["code"] == "E_IMAGE_DETECT_NOT_READY"
    server2.stop()

    server.stop()
    store.close()
    print("detect image ok")


if __name__ == "__main__":
    main()
