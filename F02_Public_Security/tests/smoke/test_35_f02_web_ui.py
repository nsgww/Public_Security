"""冒烟 35：F02 值守台事件处置与证据交互入口。"""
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
    site = load_site(str(ROOT / "config" / "site.demo.yaml"),
                     apply_overrides=False)
    tmp = Path(tempfile.mkdtemp(prefix="k3f02ui_"))
    audit = AuditLog(str(tmp / "audit.jsonl"))
    store = EventStore(str(tmp / "events.db"))
    manager = EventManager(store, str(tmp / "evidence"), site.site_id)
    gate = SignalGate(site.signal, audit=audit)
    ctx = ApiContext(
        site=site, store=store, manager=manager, gate=gate,
        auth=Auth(site.tokens), audit=audit,
        health_snapshot=lambda: {"device": {}},
    )
    server = ApiServer(ctx, host="127.0.0.1", port=0)
    server.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/",
                                    timeout=5) as response:
            assert response.status == 200
            html = response.read().decode("utf-8")
        for marker in (
            'id="event-ack-filter"',
            'id="event-page-prev"',
            'id="event-page-next"',
            'id="evidence-viewer"',
            'id="evidence-video"',
            'id="zone-segment"',
            "function renderSourceMetadata(data)",
            "scenarioByCamera[source.camera_id] = source.scenario",
            "loadSourceMetadata();",
            'setSourceStatus("无法识别点位场景，请重新打开视频接入", "bad")',
            'data-event-action="evidence"',
            'data-event-action="export"',
            'data-event-action="ack"',
            "review_required",
            "track_lost_during_crossing",
            "护栏窄带（可多个）",
            "/evidence?stage=",
            "/export",
            "查看事件证据的理由",
            "var eventPageSize = 20;",
        ):
            assert marker in html, f"WebUI 缺少 F02 功能: {marker}"
    finally:
        server.stop()
        store.close()
    print("f02 web ui ok")


if __name__ == "__main__":
    main()
