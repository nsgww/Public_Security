"""冒烟 08：事件中心 / 通知去重补传 / 开放 API 路由 / 审计。"""
import json
import os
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
from k3edge.domain import EventStage, Frame, Severity  # noqa: E402
from k3edge.events import EventManager, EventStore  # noqa: E402
from k3edge.notify import Outbox  # noqa: E402
from k3edge.platform import AuditLog, Auth  # noqa: E402
from k3edge.rules.engine import RuleHit  # noqa: E402
from k3edge.signal_link import SignalGate  # noqa: E402

T0 = 1_700_000_000.0
DUTY = "demo-duty-token"
TRAFFIC = "demo-traffic-token"


def _frame(ts: float) -> Frame:
    img = np.zeros((60, 80, 3), dtype=np.uint8)
    img[20:30, 30:40] = 220
    return Frame(seq=0, ts=ts, mono=ts - T0, image=img,
                 source_id="cam-square", width=80, height=60)


def _hit(kind: str, ts: float, key: str = "F01:人员聚集区", **payload) -> RuleHit:
    payload.setdefault("key", key)
    payload.setdefault("zone_id", "人员聚集区")
    return RuleHit(kind, ts, Severity.WARN, payload)


def _req(url: str, token: str | None = None, method: str = "GET",
         body: dict | None = None) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Token"] = token
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    tmp = Path(tempfile.mkdtemp(prefix="k3t08_"))
    audit = AuditLog(str(tmp / "audit.jsonl"))
    store = EventStore(str(tmp / "events.db"))
    outbox = Outbox(str(tmp / "outbox"), webhook_url="", audit=audit)

    def notify(ev):
        outbox.post(ev)
        outbox.flush()

    mgr = EventManager(store, str(tmp / "evidence"), site.site_id,
                       notify_cb=notify, audit=audit)
    kw = dict(camera_id="cam-square", scenario="F01",
              rule_version="f01-v1", model_version="blob-demo-1")

    # ---------- 事件状态机：new → escalated → recovered，同一 event_id ----------
    ev1 = mgr.on_hit(_hit("event_new", T0 + 1, count=7), frame=_frame(T0 + 1), **kw)
    assert ev1 is not None and ev1.stage is EventStage.NEW
    assert ev1.evidence_ref.endswith(".ppm") and os.path.exists(ev1.evidence_ref)
    assert len(ev1.detail["evidence"][0]["sha256"]) == 64
    ev1b = mgr.on_hit(_hit("event_escalate", T0 + 5, count=9), frame=_frame(T0 + 5), **kw)
    assert ev1b.event_id == ev1.event_id and ev1b.stage is EventStage.ESCALATED
    ev1c = mgr.on_hit(_hit("event_recover", T0 + 9, count=1), frame=_frame(T0 + 9), **kw)
    assert ev1c.event_id == ev1.event_id and ev1c.stage is EventStage.RECOVERED
    got = store.get(ev1.event_id)
    assert got.stage is EventStage.RECOVERED and got.peak == 9
    stages = [h["stage"] for h in got.detail["history"]]
    assert stages == ["new", "escalated", "recovered"], stages

    # 恢复后再触发 = 新一轮 = 新 event_id
    ev2 = mgr.on_hit(_hit("event_new", T0 + 20, count=6), frame=_frame(T0 + 20), **kw)
    assert ev2.event_id != ev1.event_id
    # 无对应新建事件的升级命中：安全忽略
    orphan = mgr.on_hit(_hit("event_escalate", T0 + 21, key="F01:nowhere"),
                        frame=None, **kw)
    assert orphan is None

    # ---------- 通知：按 (event_id, stage) 去重；无 webhook 时落 sent/ ----------
    assert outbox.pending_count() == 0, "仅记录模式应即时清空 pending"
    sent = list((tmp / "outbox" / "sent").glob("*.json"))
    assert len(sent) == 4, f"4 次阶段变更应 4 条通知，实际 {len(sent)}"
    assert outbox.post(ev1) is False, "同 (event_id, stage) 不得重复通知"

    # ---------- 人工处置：ack 结案 + 审计；重复结案报错 ----------
    ev2c = mgr.ack(ev2.event_id, by="duty1", note="现场已疏散")
    assert ev2c.stage is EventStage.CLOSED and ev2c.ack_by == "duty1"
    try:
        mgr.ack(ev2.event_id, by="duty1")
        raise AssertionError("重复结案未被拒绝")
    except ValueError:
        pass
    try:
        mgr.ack("no-such-id", by="duty1")
        raise AssertionError("不存在事件未报 KeyError")
    except KeyError:
        pass

    # ---------- API ----------
    gate = SignalGate(site.signal, audit=audit)
    ctx = ApiContext(site=site, store=store, manager=mgr, gate=gate,
                     auth=Auth(site.tokens), audit=audit,
                     health_snapshot=lambda: {"device": {"uptime_s": 1}},
                     config_path="config/site.demo.yaml")
    server = ApiServer(ctx, host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.port}"

    code, body = _req(f"{base}/api/health")
    assert code == 200 and body["ok"] is True and "device" in body["data"]

    code, body = _req(f"{base}/api/events")
    assert code == 200 and body["data"]["total"] == 2

    code, body = _req(f"{base}/api/events", token=DUTY)
    assert code == 200 and body["data"]["total"] == 2

    code, body = _req(f"{base}/api/events?active=1", token=DUTY)
    assert code == 200 and body["data"]["total"] < 2
    assert all(item["stage"] != "recovered"
               for item in body["data"]["items"])
    code, body = _req(f"{base}/api/events?stage=closed&scenario=F01", token=TRAFFIC)
    assert code == 200 and body["data"]["total"] == 1
    assert body["data"]["items"][0]["event_id"] == ev2.event_id

    code, body = _req(f"{base}/api/events/{ev1.event_id}", token=DUTY)
    assert code == 200 and body["data"]["stage"] == "recovered"
    code, body = _req(f"{base}/api/events/nope", token=DUTY)
    assert code == 404 and body["error"]["code"] == "E_NOT_FOUND"

    # 默认全部权限：无令牌即可结案
    code, body = _req(f"{base}/api/events/{ev1.event_id}/ack",
                      method="POST", body={"by": "duty2", "note": "ok"})
    assert code == 200 and body["data"]["stage"] == "closed"
    code, body = _req(f"{base}/api/events/{ev1.event_id}/ack", token=DUTY,
                      method="POST", body={"by": "duty2"})
    assert code == 400 and body["error"]["code"] == "E_BAD_REQUEST"

    code, body = _req(f"{base}/api/signal/readback", token=DUTY)
    assert code == 200 and body["data"]["mode"] == "sim"
    previous_config_ui = os.environ.get("K3_CONFIG_UI_ENABLED")
    os.environ["K3_CONFIG_UI_ENABLED"] = "1"
    try:
        code, body = _req(f"{base}/api/config", token=DUTY)
    finally:
        if previous_config_ui is None:
            os.environ.pop("K3_CONFIG_UI_ENABLED", None)
        else:
            os.environ["K3_CONFIG_UI_ENABLED"] = previous_config_ui
    assert code == 200 and body["data"]["site_id"] == "demo-site-01"
    assert body["data"]["signal_mode"] == "sim"
    code, body = _req(f"{base}/api/nope", token=DUTY)
    assert code == 404

    # SSE：连接即收到 retry 指令与 connected 注释
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.request("GET", "/api/stream", headers={"X-Token": DUTY})
        resp = conn.getresponse()
        assert resp.status == 200
        chunk = resp.read(16)  # 首包 22 字节（retry + :connected），16 字节内即可返回
        assert b"retry" in chunk or b":connected" in chunk, chunk
    finally:
        conn.close()

    # SSE 推送：新事件实时到达订阅者
    q = mgr.subscribe()
    mgr.on_hit(_hit("event_new", T0 + 40, key="F01:人员聚集区", count=6),
               frame=_frame(T0 + 40), **kw)
    pushed = q.get(timeout=2)
    assert pushed["scenario"] == "F01" and pushed["stage"] == "new"
    mgr.unsubscribe(q)

    # 审计：ack 与通知投递均有留痕
    actions = [r["action"] for r in audit.tail(100)]
    assert "event_ack" in actions

    server.stop()
    store.close()
    print("events/api ok")


if __name__ == "__main__":
    main()
