"""冒烟 09：端到端全链路（合成场景 → 检测跟踪 → 规则 → 事件/信控/健康）。

四个合成场景一次跑完，验证：
- F01 事件 NEW→ESCALATED→RECOVERED 同 ID 闭环，证据落盘；
- F02 确认翻越升级、放弃翻越关闭；
- F03 未让行疑似事件 + 过街需求经安全闸在模拟器中 SERVED；
- F04 信控需求经安全闸在模拟器中 SERVED；
- 健康快照、通知外发、审计留痕。
"""
import json
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiServer  # noqa: E402
from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.domain import EventStage, SignalRequestState  # noqa: E402
from k3edge.platform import TimeAuthority  # noqa: E402


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    # 演示配置 post_s=20 会拖慢全速回归；测试用短窗口验证逻辑即可。
    site.evidence = {"pre_s": 1.0, "post_s": 0.5}
    for scenario in site.scenarios:
        if scenario.scenario in ("F03", "F04"):
            scenario.params["ttl_ms"] = 120_000
    tmp = Path(tempfile.mkdtemp(prefix="k3t09_"))
    clock = TimeAuthority(probe=lambda: {
        "source": "test-ntp", "sync_status": "synchronized",
        "synchronized": True, "offset_ms": 0.0,
    })
    app = EdgeApp(site, data_dir=str(tmp), time_authority=clock)
    overlay_camera = site.cameras[0].camera_id
    app.acquire_preview_overlay(overlay_camera)
    stats = app.run(max_frames=250, speed=0)
    assert app.overlay_preview.get(overlay_camera) is not None
    app.release_preview_overlay(overlay_camera)
    assert stats["rounds"] >= 200, f"帧轮数异常: {stats}"

    # ---------- 事件总账：F01×1 + F02×2 + F03×1 ----------
    items, total = app.store.query(page_size=50)
    assert total == 4, f"事件总数 {total} != 4: {[(e.scenario, e.stage.value) for e in items]}"

    # F01：一轮聚集一个 ID，完整状态机
    f01 = [e for e in items if e.scenario == "F01"]
    assert len(f01) == 1
    ev = f01[0]
    assert ev.stage is EventStage.RECOVERED
    stages = [h["stage"] for h in ev.detail["history"]]
    assert stages == ["new", "escalated", "recovered"], stages
    assert ev.peak >= 9, f"峰值 {ev.peak}"
    assert ev.rule_version == "f01-v1" and ev.model_version == "blob-demo-1"
    snaps = [x for x in ev.detail.get("evidence", []) if x.get("kind") == "snapshot"]
    assert len(snaps) == 1 and all(Path(x["path"]).exists() for x in snaps)
    assert all(len(x["sha256"]) == 64 for x in snaps)
    assert ev.detail.get("privacy", {}).get("method") == "head_region_blur"
    assert ev.detail.get("duration_s", 0) > 0

    # F02：翻越确认（escalated）+ 放弃关闭（closed）
    f02 = sorted((e for e in items if e.scenario == "F02"), key=lambda e: e.event_time)
    assert len(f02) == 2, f"F02 事件数 {len(f02)} != 2"
    stages_by_id = {e.event_id: [h["stage"] for h in e.detail["history"]] for e in f02}
    assert ["new", "escalated"] in stages_by_id.values(), stages_by_id
    assert ["new", "closed"] in stages_by_id.values(), stages_by_id

    # F03：行人占用斑马线时车辆越线 → 疑似未让行（待人工复核）
    f03 = [e for e in items if e.scenario == "F03"]
    assert len(f03) == 1, f"F03 事件数 {len(f03)} != 1"
    assert f03[0].stage is EventStage.NEW
    assert f03[0].detail.get("candidate") is True
    assert f03[0].detail.get("reason") == "ped_on_zebra"
    assert f03[0].quality.get("ped_on_zebra", 0) >= 1
    assert f03[0].detail.get("phase_known") is True
    assert f03[0].detail.get("phase")
    assert f03[0].detail.get("timeline")

    # ---------- 信控：需求经安全闸在模拟器中被服务 ----------
    reqs = app.gate.requests()
    by_junction = {}
    for r in reqs:
        by_junction.setdefault(r.junction_id, []).append(r)
    assert "jct-demo" in by_junction and "jct-school" in by_junction
    f04_req = by_junction["jct-demo"][0]
    assert f04_req.type == "vehicle_present" and f04_req.approach_id == "east"
    assert f04_req.state is SignalRequestState.SERVED, f04_req.state
    assert f04_req.quality.get("vehicles", 0) >= 1
    f03_req = by_junction["jct-school"][0]
    assert f03_req.type == "ped_cross" and f03_req.state is SignalRequestState.SERVED
    rb = app.gate.readback()
    assert rb["mode"] == "sim" and rb["phase"] in ("P1", "P2")

    # ---------- 通知：每次阶段变更一条，全部落 sent ----------
    sent = list((tmp / "outbox" / "sent").glob("*.json"))
    assert len(sent) == 8, f"通知数 {len(sent)} != 8"
    bodies = [json.loads(p.read_text(encoding="utf-8")) for p in sent]
    assert all(b["event"]["event_id"] for b in bodies)

    # ---------- 健康：4 路源 + 计数 + 信控 ----------
    health = app.health_snapshot()
    assert len(health["sources"]) == 4
    assert health["device"]["disk_used_pct"] >= 0
    active_events = [
        event for event in items
        if event.stage in (EventStage.NEW, EventStage.ESCALATED)
    ]
    assert health["counts"]["events_open"] == len(active_events), (
        health["counts"], [(event.scenario, event.stage.value)
                           for event in active_events])
    assert health["counts"]["outbox_pending"] == 0
    assert health["signal"]["mode"] == "sim"
    assert health["signal"]["link_status"] == "simulated"
    assert health["control_link"]["status"] == "simulated"
    assert health["process"]["pid"] > 0
    assert "temperature" in health["device"]
    assert health["time"]["sync_status"] in ("unknown", "synchronized")
    assert health["notifications"]["pending_count"] == 0

    detection_views = [
        app.detections_for_camera(camera.camera_id)
        for camera in site.cameras
    ]
    assert all("detections" in item for item in detection_views)
    assert all(item["width"] > 0 and item["height"] > 0
               for item in detection_views)

    # ---------- 审计：运行/占用/信控留痕 ----------
    actions = {r["action"] for r in app.audit.tail(500)}
    assert {"occupancy", "submit", "served", "run_finished"} <= actions, actions

    # ---------- API 集成：健康匿名可查，事件需令牌 ----------
    server = ApiServer(app.api_context(), host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    with urllib.request.urlopen(f"{base}/api/health", timeout=5) as resp:
        body = json.loads(resp.read().decode())
    assert body["ok"] and len(body["data"]["sources"]) == 4
    assert body["data"]["time"]["time_source"] == "test-ntp"
    assert body["data"]["time"]["offset_ms"] == 0.0
    assert body["data"]["time"]["control_allowed"] is True
    req = urllib.request.Request(f"{base}/api/events",
                                 headers={"X-Token": "demo-duty-token"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        body = json.loads(resp.read().decode())
    assert body["ok"] and body["data"]["total"] == 4
    server.stop()
    app.close()
    print("e2e ok")


if __name__ == "__main__":
    main()
