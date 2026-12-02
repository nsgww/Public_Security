"""冒烟 12：Web 首屏（页面路由 / 关键指标区块 / 健康接口）。"""
import json
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiContext, ApiServer  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.events import EventManager, EventStore  # noqa: E402
from k3edge.platform import AuditLog, Auth  # noqa: E402
from k3edge.signal_link import SignalGate  # noqa: E402


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    tmp = Path(tempfile.mkdtemp(prefix="k3t12_"))
    audit = AuditLog(str(tmp / "audit.jsonl"))
    store = EventStore(str(tmp / "events.db"))
    mgr = EventManager(store, str(tmp / "evidence"), site.site_id)
    gate = SignalGate(site.signal, audit=audit)
    ctx = ApiContext(site=site, store=store, manager=mgr, gate=gate,
                     auth=Auth(site.tokens), audit=audit,
                     health_snapshot=lambda: {"ok": True, "sources": []})
    server = ApiServer(ctx, host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    try:
        with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("text/html")
            html = resp.read().decode("utf-8")
        for mark in ("边缘值守台", "视频在线率", "未处理事件", "磁盘使用率",
                     "信控模式", "算法与视频状态", "事件处置"):
            assert mark in html, f"页面缺少区块: {mark}"
        assert "实时画面" in html
        assert "/api/preview/stream" in html
        assert 'id="detection-canvas"' in html
        assert 'id="detection-toggle"' in html
        assert "/api/detections?camera_id=" in html
        assert "drawDetectionCanvas" in html
        assert "loadDetections" in html
        assert "区域标定" in html
        assert "zone-canvas" in html
        assert 'id="zone-area"' not in html
        assert "/api/zones" in html
        assert "scene-switch" in html
        assert "video-hud" in html
        assert "视频接入" in html
        assert "source-type" in html
        assert "source-file" in html
        assert "/api/sources/upload" in html
        assert "source-toolbar" in html
        assert 'id="source-disconnect"' in html
        assert '<option value="none">未接入</option>' not in html
        assert 'source: "none"' in html
        assert "disconnectSource" in html
        assert "recoverStalledPreview" in html
        assert 'class="header-status"' in html
        assert 'class="token-wrap"' in html
        assert 'class="brand-mark"' not in html
        assert ">K3<" not in html
        assert "RTCPeerConnection" not in html
        assert "startWebRtcPreview" not in html
        assert "duty 只读令牌" not in html
        assert 'id="model-image-toggle"' in html
        assert 'id="threshold-warn-s"' in html
        assert 'id="threshold-queue-escalate-s"' in html
        assert 'id="threshold-toggle" class="h2-btn" type="button" hidden' in html
        assert 'scenarioByCamera[cameraId] !== "F01"' in html
        assert 'id="event-scope-toggle"' in html
        assert 'id="event-search-form"' in html
        assert 'id="event-point-filter"' in html
        assert 'id="event-scenario-filter"' in html
        assert 'id="event-since-filter"' in html
        assert 'id="event-until-filter"' in html
        assert 'id="event-stage-filter"' in html
        assert 'id="event-ack-filter"' in html
        assert 'id="event-reset"' in html
        assert 'id="event-page-prev"' in html
        assert 'id="event-page-next"' in html
        assert 'id="event-page-info"' in html
        assert "全部处置状态" in html
        assert "point_id=" in html
        assert "since=" in html and "until=" in html
        assert "stage=" in html
        assert "disposition_status=" in html
        assert "function eventDateFilterToIso(value, label)" in html
        assert 'data-event-action="ack"' in html
        assert "function renderEventPager(total)" in html
        assert 'id="f03-panel"' in html
        assert 'id="f03-manual-request"' in html
        assert 'id="f03-manual-cancel"' in html
        assert 'id="f03-takeover"' in html
        assert 'id="f03-operator"' in html
        assert 'id="f03-req-n"' in html
        assert 'id="f03-req-s"' in html
        assert 'id="f03-esc-n"' in html
        assert 'id="f03-esc-s"' in html
        assert 'id="f03-threshold-save"' in html
        assert "/api/f03/status?camera_id=" in html
        assert "/api/f03/thresholds?camera_id=" in html
        assert "/api/f03/manual-crossing" in html
        assert "/api/f03/takeover" in html
        assert "review_reasons" in html
        assert "phase_unknown" in html
        assert 'id="model-select"' in html
        assert 'id="image-detect-file"' in html
        assert "/api/detect/image" in html
        assert "配置管理" in html
        assert "config-editor" in html
        assert 'id="config-toggle"' in html
        assert 'hidden>系统配置</button>' in html
        assert 'id="config-panel" hidden' in html
        assert "configUiEnabled" in html
        assert "function renderSourceMetadata(data)" in html
        assert "scenarioByCamera[source.camera_id] = source.scenario" in html
        assert "loadSourceMetadata();" in html
        assert 'setSourceStatus("无法识别点位场景，请重新打开视频接入", "bad")' in html
        req = urllib.request.Request(f"{base}/api/health")
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode())
        assert body["ok"] is True
    finally:
        server.stop()
        store.close()
    print("web ui ok")


if __name__ == "__main__":
    main()
