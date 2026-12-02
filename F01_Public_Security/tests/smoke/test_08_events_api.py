"""冒烟 08：事件中心 / 通知去重补传 / 开放 API 路由 / 审计。"""
import json
import os
import sqlite3
import sys
import tempfile
import time
from dataclasses import replace
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiContext, ApiServer  # noqa: E402
from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.domain import (EventStage, Frame, Severity, SignalRequest,
                           iso_from_ts)  # noqa: E402
from k3edge.events import EventManager, EventStore  # noqa: E402
from k3edge.events.evidence import ppm_to_png  # noqa: E402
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


def _req_bytes(url: str, token: str | None = None) -> tuple[int, bytes, str]:
    headers = {"X-Token": token} if token else {}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return (response.status, response.read(),
                    response.headers.get("Content-Type", ""))
    except urllib.error.HTTPError as error:
        return (error.code, error.read(),
                error.headers.get("Content-Type", ""))


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    tmp = Path(tempfile.mkdtemp(prefix="k3t08_"))
    legacy_db = tmp / "legacy-events.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute(
        "CREATE TABLE events (event_id TEXT PRIMARY KEY, site_id TEXT, "
        "camera_id TEXT, scenario TEXT, stage TEXT, severity TEXT, "
        "event_time TEXT, rule_version TEXT, model_version TEXT, zone_id TEXT, "
        "count INTEGER, peak INTEGER, quality TEXT, evidence_ref TEXT, "
        "detail TEXT, ack_by TEXT, ack_note TEXT)")
    conn.execute(
        "INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy-1", "site", "camera", "F01", "new", "warn",
         "2026-01-01T00:00:00+00:00", "r1", "m1", "", 0, 0,
         "{}", "", "{}", "", ""))
    conn.commit()
    conn.close()
    legacy_store = EventStore(str(legacy_db))
    assert legacy_store.get("legacy-1").status_version == 1
    legacy_store.close()
    audit = AuditLog(str(tmp / "audit.jsonl"))
    store = EventStore(str(tmp / "events.db"))
    outbox = Outbox(str(tmp / "outbox"), webhook_url="", audit=audit)

    def notify(ev):
        outbox.post(ev)
        outbox.flush()

    mgr = EventManager(
        store, str(tmp / "evidence"), site.site_id,
        notify_cb=notify, audit=audit,
        time_info_cb=lambda: {
            "source": "test-ntp", "sync_status": "synchronized",
            "offset_ms": 1.25, "sampled_at": iso_from_ts(T0),
            "clock_jump": False,
        })
    evidence_app = EdgeApp.__new__(EdgeApp)
    evidence_app.store = store
    evidence_app.manager = mgr
    kw = dict(camera_id="cam-square", scenario="F01",
              rule_version="f01-v1", model_version="blob-demo-1")

    # ---------- 事件状态机：new → escalated → recovered，同一 event_id ----------
    ev1 = mgr.on_hit(_hit("event_new", T0 + 1, count=7), frame=_frame(T0 + 1), **kw)
    assert ev1 is not None and ev1.stage is EventStage.NEW
    assert ev1.status_version == 1
    assert ev1.evidence_ref.endswith(".ppm") and os.path.exists(ev1.evidence_ref)
    assert len(ev1.detail["evidence"][0]["sha256"]) == 64
    ev1b = mgr.on_hit(_hit("event_escalate", T0 + 5, count=9), frame=_frame(T0 + 5), **kw)
    assert ev1b.event_id == ev1.event_id and ev1b.stage is EventStage.ESCALATED
    assert ev1b.status_version == 2
    ev1c = mgr.on_hit(_hit("event_recover", T0 + 9, count=1), frame=_frame(T0 + 9), **kw)
    assert ev1c.event_id == ev1.event_id and ev1c.stage is EventStage.RECOVERED
    assert ev1c.status_version == 3
    got = store.get(ev1.event_id)
    assert got.stage is EventStage.RECOVERED and got.peak == 9
    assert got.status_version == 3
    assert got.detail["time"]["source"] == "test-ntp"
    assert got.detail["time"]["offset_ms"] == 1.25
    stages = [h["stage"] for h in got.detail["history"]]
    assert stages == ["new", "escalated", "recovered"], stages

    # 恢复后再触发 = 新一轮 = 新 event_id
    ev2 = mgr.on_hit(_hit("event_new", T0 + 20, count=6), frame=_frame(T0 + 20), **kw)
    assert ev2.event_id != ev1.event_id
    # 无对应新建事件的升级命中：安全忽略
    orphan = mgr.on_hit(_hit("event_escalate", T0 + 21, key="F01:nowhere"),
                        frame=None, **kw)
    assert orphan is None

    # ---------- 通知：按 (event_id, status_version) 去重 ----------
    assert outbox.pending_count() == 0, "仅记录模式应即时清空 pending"
    sent = list((tmp / "outbox" / "sent").glob("*.json"))
    assert len(sent) == 4, f"4 次阶段变更应 4 条通知，实际 {len(sent)}"
    assert outbox.post(ev1) is False, "同状态版本不得重复通知"
    assert outbox.post(ev1b) is False, "同事件不同状态阶段已分别投递"
    restored_outbox = Outbox(str(tmp / "outbox"), webhook_url="", audit=audit)
    assert restored_outbox.post(ev1b) is False, "重启后应从嵌套事件恢复去重键"
    version_probe = Outbox(str(tmp / "version-probe"), webhook_url="")
    same_stage_new_version = replace(ev1c, status_version=4)
    assert version_probe.post(ev1c) is True
    assert version_probe.post(same_stage_new_version) is True
    assert version_probe.post(same_stage_new_version) is False
    retry_dir = tmp / "retry-outbox"
    queued_outbox = Outbox(str(retry_dir), webhook_url="http://example.invalid")
    assert queued_outbox.reconcile_events([ev1]) == 1
    assert queued_outbox.reconcile_events([ev1]) == 0
    recovered_outbox = Outbox(
        str(retry_dir), webhook_url="http://example.invalid")
    recovered_outbox._deliver = lambda path: True
    recovered_outbox.start_retry(interval_s=0.05)
    retry_deadline = time.monotonic() + 1.0
    while recovered_outbox.pending_count() and time.monotonic() < retry_deadline:
        time.sleep(0.01)
    recovered_outbox.close()
    assert recovered_outbox.pending_count() == 0
    assert len(list((retry_dir / "sent").glob("*.json"))) == 1
    key = Outbox._idempotency_key(
        json.dumps({"event": ev1.to_dict()}).encode("utf-8"))
    assert key == f"{ev1.event_id}:{ev1.status_version}"

    # ---------- 人工处置：ack 结案 + 审计；重复结案报错 ----------
    ev2c = mgr.ack(ev2.event_id, by="duty1", note="现场已疏散")
    assert ev2c.stage is EventStage.CLOSED and ev2c.ack_by == "duty1"
    assert ev2c.status_version == 2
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
    observed = time.time()
    request = SignalRequest(
        request_id=SignalRequest.new_id(), junction_id="jct-demo",
        approach_id="east", type="vehicle_present",
        observed_at=iso_from_ts(observed),
        expires_at=iso_from_ts(observed + 30), ttl_ms=30000,
        observed_ts=observed, expires_ts=observed + 30,
        quality={"test": True}, config_version=site.config_version)
    gate.submit(request, observed)
    ctx = ApiContext(site=site, store=store, manager=mgr, gate=gate,
                     auth=Auth(site.tokens), audit=audit,
                     health_snapshot=lambda: {"device": {"uptime_s": 1}},
                     config_path="config/site.demo.yaml",
                     evidence_get=evidence_app.event_snapshot_png)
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
    code, body = _req(
        f"{base}/api/events?point_id={site.site_id}&camera_id=cam-square"
        "&scenario=F01&stage=closed&disposition_status=acknowledged"
        "&since=2023-11-15T06%3A13%3A30%2B08%3A00"
        "&until=2023-11-15T06%3A13%3A50%2B08%3A00&page=1&page_size=1",
        token=TRAFFIC)
    assert code == 200 and body["data"]["total"] == 1
    assert body["data"]["page"] == 1 and body["data"]["total_pages"] == 1
    assert body["data"]["items"][0]["event_id"] == ev2.event_id
    assert body["data"]["items"][0]["disposition_status"] == "acknowledged"
    code, body = _req(
        f"{base}/api/events?disposition_status=pending&page=1&page_size=1",
        token=TRAFFIC)
    assert code == 200 and body["data"]["total"] == 1
    assert body["data"]["items"][0]["event_id"] == ev1.event_id
    code, body = _req(
        f"{base}/api/events?page=1&page_size=1", token=TRAFFIC)
    assert code == 200 and body["data"]["total"] == 2
    first_page_id = body["data"]["items"][0]["event_id"]
    assert body["data"]["page"] == 1 and body["data"]["total_pages"] == 2
    code, body = _req(
        f"{base}/api/events?page=2&page_size=1", token=TRAFFIC)
    assert code == 200 and body["data"]["page"] == 2
    assert body["data"]["items"][0]["event_id"] != first_page_id
    code, body = _req(f"{base}/api/events?page=0", token=TRAFFIC)
    assert code == 400 and body["error"]["code"] == "E_BAD_REQUEST"
    code, body = _req(
        f"{base}/api/events?since=2026-01-01T00%3A00%3A00", token=TRAFFIC)
    assert code == 400 and body["error"]["code"] == "E_BAD_REQUEST"

    code, body = _req(f"{base}/api/events/{ev1.event_id}", token=DUTY)
    assert (code == 200 and body["data"]["stage"] == "recovered"
            and body["data"]["status_version"] == 3)
    code, image, content_type = _req_bytes(
        f"{base}/api/events/{ev1.event_id}/snapshot", token=DUTY)
    assert code == 200 and content_type == "image/png"
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    code, body = _req(f"{base}/api/events/nope", token=DUTY)
    assert code == 404 and body["error"]["code"] == "E_NOT_FOUND"

    no_snapshot = mgr.on_hit(
        _hit("event_new", T0 + 41, key="F01:no-snapshot", count=3),
        frame=None, **kw)
    assert no_snapshot is not None
    assert mgr.update_active_durations(
        "cam-square", T0 + 44, now_mono=time.monotonic() + 2) == 1
    duration_event = store.get(no_snapshot.event_id)
    assert duration_event.detail["duration_s"] == 3.0
    assert duration_event.detail["duration_updated_at"]
    code, body = _req(
        f"{base}/api/events/{no_snapshot.event_id}/snapshot", token=DUTY)
    assert code == 404 and body["error"]["code"] == "E_EVIDENCE_NOT_FOUND"
    no_snapshot.evidence_ref = str(tmp / "outside.ppm")
    store.upsert(no_snapshot)
    code, body = _req(
        f"{base}/api/events/{no_snapshot.event_id}/snapshot", token=DUTY)
    assert code == 500 and body["error"]["code"] == "E_EVIDENCE_INVALID"

    # 默认全部权限：无令牌即可结案
    code, body = _req(f"{base}/api/events/{ev1.event_id}/ack",
                      method="POST", body={"by": "duty2", "note": "ok"})
    assert code == 200 and body["data"]["stage"] == "closed"
    code, body = _req(f"{base}/api/events/{ev1.event_id}/ack", token=DUTY,
                      method="POST", body={"by": "duty2"})
    assert code == 400 and body["error"]["code"] == "E_BAD_REQUEST"

    code, body = _req(f"{base}/api/signal/readback", token=DUTY)
    assert code == 200 and body["data"]["mode"] == "sim"
    code, body = _req(
        f"{base}/api/signal/requests?request_id={request.request_id}&page_size=1",
        token=DUTY)
    assert code == 200 and body["data"]["total"] == 1
    signal_data = body["data"]["items"][0]
    assert signal_data["request_id"] == request.request_id
    assert signal_data["receipt"]["status"] == "accepted"
    assert signal_data["config_version"] == site.config_version
    code, body = _req(f"{base}/api/config", token=DUTY)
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

    restart_store = EventStore(str(tmp / "restart-events.db"), audit=audit)
    assert restart_store.integrity_status["status"] == "ok"
    restart_store.upsert(ev1)
    with open(ev1.evidence_ref, "ab") as evidence_file:
        evidence_file.write(b"tamper")
    EventManager(
        restart_store, str(tmp / "evidence"), site.site_id, audit=audit)
    checked = restart_store.get(ev1.event_id)
    assert checked.detail["evidence_integrity"]["status"] == "degraded"
    assert any(item.get("integrity_error") == "sha256_mismatch"
               for item in checked.detail["evidence"])
    restart_store.close()

    # 审计：ack 与通知投递均有留痕
    actions = [r["action"] for r in audit.tail(100)]
    assert "event_ack" in actions

    server.stop()
    store.close()
    print("events/api ok")


if __name__ == "__main__":
    main()
