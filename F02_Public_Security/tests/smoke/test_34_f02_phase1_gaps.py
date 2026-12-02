"""冒烟 34：一期补齐项 —— 遮挡区待复核 / 证据回看导出 / 处置筛选 / 留存清理。"""
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiContext, ApiServer  # noqa: E402
from k3edge.config.models import ScenarioCfg, ZoneCfg  # noqa: E402
from k3edge.domain import Detection, Frame, ObjClass, Track  # noqa: E402
from k3edge.events import (ClipBuffer, ClipRecorder, EventManager,  # noqa: E402
                           EventStore, cleanup_evidence)
from k3edge.platform import AuditLog, Auth  # noqa: E402
from k3edge.rules.scenarios.f02_fence import F02FenceRule  # noqa: E402
from k3edge.signal_link import SignalGate  # noqa: E402

DUTY = "demo-duty-token"


def person(tid: float, x: float, y: float, ts: float) -> Track:
    w, h = 0.02, 0.04
    det = Detection(cls=ObjClass.PERSON, conf=0.9,
                    x=x - w / 2, y=y - h, w=w, h=h)
    trk = Track(track_id=int(tid), cls=ObjClass.PERSON, det=det,
                first_seen=ts, last_seen=ts)
    trk.trail.append((ts, x, y))
    return trk


def _req(url, token=None, method="GET", body=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Token"] = token
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def _f02_cfg() -> ScenarioCfg:
    return ScenarioCfg(
        scenario="F02", camera_id="cam-f02", rule_version="f02-test",
        zones=[
            ZoneCfg("A侧", "polygon", [[0.0, 0.2], [0.45, 0.2], [0.45, 0.8], [0.0, 0.8]],
                    {"category": "side_a"}),
            ZoneCfg("护栏带", "band", [[0.45, 0.2], [0.55, 0.2], [0.55, 0.8], [0.45, 0.8]],
                    {"category": "fence_band"}),
            ZoneCfg("B侧", "polygon", [[0.55, 0.2], [1.0, 0.2], [1.0, 0.8], [0.55, 0.8]],
                    {"category": "side_b"}),
            ZoneCfg("遮挡区", "polygon", [[0.55, 0.6], [1.0, 0.6], [1.0, 0.8], [0.55, 0.8]],
                    {"category": "occlusion"}),
        ])


def main() -> None:
    # ---------- 1) 翻越期间进入遮挡区 → 确认降级为待复核 ----------
    rule = F02FenceRule(_f02_cfg())
    hits = []
    # A侧 → 护栏带 → B侧遮挡子区(0.7,0.7) → B侧非遮挡区(0.7,0.3) 确认
    for i, (x, y) in enumerate([(0.30, 0.50), (0.50, 0.50),
                                (0.70, 0.70), (0.70, 0.30)]):
        hits.extend(rule.update(i * 1.0, [person(1, x, y, i * 1.0)]))
    kinds = [h.kind for h in hits]
    assert kinds == ["event_new", "event_escalate"], kinds
    esc = hits[1]
    assert esc.payload["review_required"] is True, esc.payload
    assert esc.payload["review_reason"] == "occluded_exit"

    # 非遮挡离开 → 正常确认（不待复核）
    rule2 = F02FenceRule(_f02_cfg())
    hits2 = []
    for i, (x, y) in enumerate([(0.30, 0.30), (0.50, 0.30), (0.70, 0.30)]):
        hits2.extend(rule2.update(i * 1.0, [person(2, x, y, i * 1.0)]))
    assert hits2[1].payload["review_required"] is False

    # 录像不可用或触发帧缺失时，事件仍保留并明确标记证据状态。
    state_tmp = Path(tempfile.mkdtemp(prefix="k3t34_state_"))
    state_store = EventStore(str(state_tmp / "events.db"))
    disabled_recorder = ClipRecorder(
        ClipBuffer(window_s=2.0, max_frames=20),
        str(state_tmp / "evidence"), enabled=False)
    state_manager = EventManager(
        state_store, str(state_tmp / "evidence"), "f02-fence",
        clip_recorder=disabled_recorder)
    from k3edge.domain import Severity
    from k3edge.rules.engine import RuleHit
    state_frame = Frame(
        seq=1, ts=10.0, mono=10.0,
        image=np.zeros((32, 32, 3), dtype=np.uint8),
        source_id="cam-f02", width=32, height=32)
    disabled_event = state_manager.on_hit(
        RuleHit("event_new", 10.0, Severity.WARN,
                {"key": "F02:disabled", "candidate": True}),
        camera_id="cam-f02", scenario="F02", rule_version="test",
        model_version="test", frame=state_frame)
    disabled_clip = next(
        item for item in state_store.get(disabled_event.event_id).detail["evidence"]
        if item["kind"] == "clip")
    assert disabled_clip["status"] == "disabled", disabled_clip
    assert disabled_clip["error"] == "disabled_by_config", disabled_clip
    missing_event = state_manager.on_hit(
        RuleHit("event_new", 11.0, Severity.WARN,
                {"key": "F02:missing", "candidate": True}),
        camera_id="cam-f02", scenario="F02", rule_version="test",
        model_version="test", frame=None)
    missing_clip = next(
        item for item in state_store.get(missing_event.event_id).detail["evidence"]
        if item["kind"] == "clip")
    assert missing_clip["status"] == "missing", missing_clip
    assert missing_clip["error"] == "trigger_frame_missing", missing_clip
    disabled_recorder.close()
    state_store.close()

    # ---------- 2) 证据回看 / 导出 / 处置筛选 / 审计 ----------
    import shutil
    if shutil.which("ffmpeg") is None:
        print("f02 phase1 gaps: API 部分跳过（ffmpeg 缺失）")
        return
    tmp = Path(tempfile.mkdtemp(prefix="k3t34_"))
    store = EventStore(str(tmp / "events.db"))
    audit = AuditLog(str(tmp / "audit.jsonl"))
    buf = ClipBuffer(window_s=5.0, max_frames=200)
    rec = ClipRecorder(buf, str(tmp / "evidence"), pre_s=1.0, post_s=1.0,
                       grace_s=1.0)
    mgr = EventManager(store, str(tmp / "evidence"), "f02-fence",
                       audit=audit, clip_recorder=rec,
                       source_uri="rtsp://operator:secret@cam:554/101?token=secret")
    fps = 10
    trig = 102.0
    for i in range(25):
        img = np.zeros((90, 160, 3), dtype=np.uint8)
        img[20:40, 10 + i * 5:30 + i * 5] = 220
        buf.push("cam-f02", 100.0 + i / fps, img)
    img = np.zeros((90, 160, 3), dtype=np.uint8)
    img[20:40, 120:140] = 220
    frame = Frame(seq=20, ts=trig, mono=trig, image=img,
                  source_id="cam-f02", width=160, height=90)
    from k3edge.rules.engine import RuleHit
    from k3edge.domain import Severity
    ev = mgr.on_hit(RuleHit("event_new", trig, Severity.WARN,
                            {"key": "F02:9", "zone_id": "护栏带",
                             "track_id": 9, "candidate": True}),
                    camera_id="cam-f02", scenario="F02",
                    rule_version="f02-test", model_version="blob-demo-1",
                    frame=frame, fps=fps)
    # 等片段生成
    clip = None
    deadline = time.time() + 30
    while time.time() < deadline:
        clips = [x for x in store.get(ev.event_id).detail.get("evidence", [])
                 if x.get("kind") == "clip"]
        if clips and clips[0].get("status") != "pending":
            clip = clips[0]
            break
        time.sleep(0.2)
    assert clip is not None, "片段未生成"
    assert clip.get("start_iso") and clip.get("end_iso"), clip
    assert clip.get("status") == "ready", clip
    assert clip.get("actual_start_iso") and clip.get("actual_end_iso"), clip
    assert clip.get("source_uri") == "rtsp://cam:554/101", clip
    assert "secret" not in json.dumps(store.get(ev.event_id).detail)

    # API
    from k3edge.config import load_site
    site = load_site(str(ROOT / "config" / "site.demo.yaml"),
                     apply_overrides=False)
    gate = SignalGate(site.signal, audit=audit)
    ctx = ApiContext(site=site, store=store, manager=mgr, gate=gate,
                     auth=Auth(site.tokens), audit=audit,
                     health_snapshot=lambda: {"device": {}},
                     config_path="config/site.demo.yaml")
    server = ApiServer(ctx, host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.port}"

    # 处置状态筛选
    code, body, _ = _req(f"{base}/api/events?ack=pending", token=DUTY)
    assert code == 200
    assert json.loads(body)["data"]["total"] == 1
    mgr.ack(ev.event_id, by="duty1", note="ok")
    code, body, _ = _req(f"{base}/api/events?ack=acknowledged", token=DUTY)
    assert json.loads(body)["data"]["total"] == 1
    code, body, _ = _req(f"{base}/api/events?ack=pending", token=DUTY)
    assert json.loads(body)["data"]["total"] == 0

    # 证据回看（带理由，记审计）
    from urllib.parse import quote
    code, body, headers = _req(
        f"{base}/api/events/{ev.event_id}/evidence?stage=new_clip&reason={quote('复核翻越')}",
        token=DUTY)
    assert code == 200 and headers.get("Content-Type") == "video/mp4"
    assert len(body) > 0
    actions = [r["action"] for r in audit.tail(50)]
    assert "evidence_view" in actions
    code, _, _ = _req(
        f"{base}/api/events/{ev.event_id}/evidence?stage=new_clip",
        token=DUTY)
    assert code == 400

    # 证据路径必须限制在证据目录内，不能通过事件元数据读取任意文件。
    outside = tmp / "outside.mp4"
    outside.write_bytes(b"not event evidence")
    current = store.get(ev.event_id)
    current.detail.setdefault("evidence", []).append({
        "stage": "outside_clip", "kind": "clip", "path": str(outside),
    })
    store.upsert(current)
    code, _, _ = _req(
        f"{base}/api/events/{ev.event_id}/evidence?stage=outside_clip&reason={quote('复核')}",
        token=DUTY)
    assert code == 404

    # 导出 ZIP + 元数据 + 审计
    code, body, headers = _req(f"{base}/api/events/{ev.event_id}/export",
                               token=DUTY)
    assert code == 200 and headers.get("Content-Type") == "application/zip"
    zpath = tmp / "export.zip"
    zpath.write_bytes(body)
    with zipfile.ZipFile(zpath) as zf:
        names = zf.namelist()
        assert "event_metadata.json" in names
        meta = json.loads(zf.read("event_metadata.json").decode("utf-8"))
        assert meta["event"]["event_id"] == ev.event_id
        assert meta["evidence_files"], meta
        clip_meta = next(f for f in meta["evidence_files"]
                         if f["kind"] == "clip")
        assert clip_meta["source_uri"] == "rtsp://cam/101"
        assert clip_meta["start_iso"] and clip_meta["end_iso"]
        assert clip_meta["status"] == "ready", clip_meta
        assert clip_meta.get("actual_start_iso") and clip_meta.get("actual_end_iso")
    assert "evidence_export" in [r["action"] for r in audit.tail(50)]
    server.stop()

    review_event = mgr.on_hit(
        RuleHit("event_new", trig + 5, Severity.WARN, {
            "key": "F02:review-1",
            "track_id": 10,
            "candidate": False,
            "review_required": True,
            "review_reason": "track_lost_during_crossing",
            "direction": "a_to_b",
        }),
        camera_id="cam-f02", scenario="F02",
        rule_version="f02-test", model_version="blob-demo-1",
        frame=None, fps=fps)
    review_detail = store.get(review_event.event_id).detail
    assert review_detail["review_required"] is True
    assert review_detail["review_reason"] == "track_lost_during_crossing"
    assert review_detail["direction"] == "a_to_b"

    # ---------- 3) 留存清理：到期且未锁定才删除 ----------
    evdir = tmp / "evidence"
    old_file = evdir / "old-event.new.mp4"
    old_file.write_bytes(b"x" * 128)
    old_time = time.time() - 40 * 86400
    os.utime(old_file, (old_time, old_time))
    # 未结案事件（锁定）：old-event 不在 store，视为未锁定 → 可清理
    result = cleanup_evidence(str(evdir), store, retention_days=30.0,
                              audit=audit)
    assert result["removed"] >= 1 and not old_file.exists(), result
    # 新文件（未到期）保留
    assert result["bytes"] >= 128

    rec.close()
    store.close()
    print("f02 phase1 gaps ok")


if __name__ == "__main__":
    main()
