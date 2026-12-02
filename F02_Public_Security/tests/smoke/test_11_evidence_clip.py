"""冒烟 11：事件证据短片（前 pre_s + 后 post_s 窗口 + SHA-256 + 截断标记）。"""
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.domain import Frame, Severity  # noqa: E402
from k3edge.events import clips as clips_module  # noqa: E402
from k3edge.events import ClipBuffer, ClipRecorder, EventManager, EventStore  # noqa: E402
from k3edge.rules.engine import RuleHit  # noqa: E402


def main() -> None:
    if shutil.which("ffmpeg") is None:
        print("evidence clip skipped (ffmpeg not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="k3t11_"))
    store = EventStore(str(tmp / "events.db"))
    buf = ClipBuffer(window_s=5.0, max_frames=200)
    rec = ClipRecorder(buf, str(tmp / "evidence"),
                       pre_s=2.0, post_s=1.0, grace_s=2.0)
    mgr = EventManager(store, str(tmp / "evidence"), "demo-site-01",
                       clip_recorder=rec)

    fps = 10
    trigger_ts = 102.0
    for i in range(32):           # 推送 100.0 ~ 103.1，覆盖前 2s(100.0~102)和后 1s
        img = np.zeros((90, 160, 3), dtype=np.uint8)
        img[20:40, 10 + i * 8:30 + i * 8] = 220
        buf.push("cam-clip", 100.0 + i / fps, img)
    trigger_img = np.zeros((90, 160, 3), dtype=np.uint8)
    trigger_img[20:40, 100:120] = 220
    last = Frame(seq=20, ts=trigger_ts, mono=trigger_ts, image=trigger_img,
                 source_id="cam-clip", width=160, height=90)

    hit = RuleHit("event_new", trigger_ts, Severity.WARN,
                  {"key": "CLIP:1", "zone_id": "z1", "count": 1})
    ev = mgr.on_hit(hit, camera_id="cam-clip", scenario="F01",
                    rule_version="f01-v1", model_version="blob-demo-1",
                    frame=last, fps=fps)
    assert ev is not None

    clip = None
    deadline = time.time() + 30
    while time.time() < deadline:
        cur = store.get(ev.event_id)
        clips = [x for x in cur.detail.get("evidence", []) if x.get("kind") == "clip"]
        if clips and clips[0].get("status") != "pending":
            clip = clips[0]
            break
        time.sleep(0.2)
    assert clip is not None, "30 秒内未生成事件短片"
    path = Path(clip["path"])
    assert path.exists() and path.suffix == ".mp4" and path.stat().st_size > 0
    assert len(clip["sha256"]) == 64
    assert clip["duration_s"] >= 2.8, clip   # 前 2s + 后 1s ≈ 2.9s
    assert clip.get("truncated") is False, clip
    assert clip.get("status") == "ready", clip
    assert clip.get("actual_start_iso") and clip.get("actual_end_iso"), clip

    rec.close()
    store.close()

    # 截断场景：触发后没有后续帧，应标记 truncated=True
    tmp2 = Path(tempfile.mkdtemp(prefix="k3t11b_"))
    store2 = EventStore(str(tmp2 / "events.db"))
    buf2 = ClipBuffer(window_s=5.0, max_frames=200)
    rec2 = ClipRecorder(buf2, str(tmp2 / "evidence"),
                        pre_s=1.0, post_s=1.0, grace_s=0.2)
    mgr2 = EventManager(store2, str(tmp2 / "evidence"), "demo-site-01",
                        clip_recorder=rec2)
    for i in range(15):
        img = np.zeros((90, 160, 3), dtype=np.uint8)
        buf2.push("cam-x", 200.0 + i / fps, img)
    trigger2 = 200.0 + 14 / fps
    hit2 = RuleHit("event_new", trigger2, Severity.WARN,
                   {"key": "CLIP:2", "zone_id": "z2", "count": 1})
    ev2 = mgr2.on_hit(hit2, camera_id="cam-x", scenario="F02",
                      rule_version="f02-v1", model_version="blob-demo-1",
                      frame=Frame(seq=14, ts=trigger2, mono=trigger2, image=img,
                                  source_id="cam-x", width=160, height=90),
                      fps=fps)
    clip2 = None
    deadline = time.time() + 30
    while time.time() < deadline:
        cur = store2.get(ev2.event_id)
        clips = [x for x in cur.detail.get("evidence", []) if x.get("kind") == "clip"]
        if clips and clips[0].get("status") != "pending":
            clip2 = clips[0]
            break
        time.sleep(0.2)
    assert clip2 is not None, "截断场景未生成短片"
    assert clip2.get("truncated") is True, clip2
    assert clip2.get("status") == "ready", clip2
    assert clip2.get("actual_start_iso") and clip2.get("actual_end_iso"), clip2

    rec2.close()
    store2.close()

    # 只有后录没有问题，但前录缓存不足必须记录实际起点并标记截断。
    tmp3 = Path(tempfile.mkdtemp(prefix="k3t11c_"))
    store3 = EventStore(str(tmp3 / "events.db"))
    buf3 = ClipBuffer(window_s=5.0, max_frames=200)
    rec3 = ClipRecorder(buf3, str(tmp3 / "evidence"),
                        pre_s=1.0, post_s=1.0, grace_s=0.2)
    mgr3 = EventManager(store3, str(tmp3 / "evidence"), "demo-site-01",
                        clip_recorder=rec3)
    for i in range(13):
        img3 = np.zeros((90, 160, 3), dtype=np.uint8)
        buf3.push("cam-pre-missing", 300.0 + i / fps, img3)
    trigger3 = 300.0
    ev3 = mgr3.on_hit(
        RuleHit("event_new", trigger3, Severity.WARN,
                {"key": "CLIP:3", "zone_id": "z3", "count": 1}),
        camera_id="cam-pre-missing", scenario="F02",
        rule_version="f02-v1", model_version="blob-demo-1",
        frame=Frame(seq=0, ts=trigger3, mono=trigger3, image=img3,
                    source_id="cam-pre-missing", width=160, height=90),
        fps=fps)
    clip3 = None
    deadline = time.time() + 30
    while time.time() < deadline:
        cur = store3.get(ev3.event_id)
        clips = [x for x in cur.detail.get("evidence", [])
                 if x.get("kind") == "clip"]
        if clips and clips[0].get("status") != "pending":
            clip3 = clips[0]
            break
        time.sleep(0.2)
    assert clip3 is not None and clip3.get("status") == "ready", clip3
    assert clip3.get("truncated") is True, clip3
    assert clip3.get("actual_start_iso") and clip3.get("actual_end_iso"), clip3

    rec3.close()
    store3.close()

    # 编码器线程意外抛错时，事件状态必须结束为 failed，不能永久 pending。
    tmp4 = Path(tempfile.mkdtemp(prefix="k3t11d_"))
    store4 = EventStore(str(tmp4 / "events.db"))
    buf4 = ClipBuffer(window_s=2.0, max_frames=20)
    for i in range(3):
        buf4.push("cam-worker-error", 400.0 + i / fps,
                  np.zeros((90, 160, 3), dtype=np.uint8))
    original_encoder = clips_module._encode_ppm_clip

    def broken_encoder(*_args, **_kwargs):
        raise RuntimeError("simulated encoder error")

    clips_module._encode_ppm_clip = broken_encoder
    rec4 = ClipRecorder(buf4, str(tmp4 / "evidence"),
                        pre_s=0.0, post_s=0.1, grace_s=0.1)
    mgr4 = EventManager(store4, str(tmp4 / "evidence"), "demo-site-01",
                        clip_recorder=rec4)
    ev4 = mgr4.on_hit(
        RuleHit("event_new", 400.0, Severity.WARN,
                {"key": "CLIP:4", "zone_id": "z4", "count": 1}),
        camera_id="cam-worker-error", scenario="F02",
        rule_version="f02-v1", model_version="blob-demo-1",
        frame=Frame(seq=0, ts=400.0, mono=400.0,
                    image=np.zeros((90, 160, 3), dtype=np.uint8),
                    source_id="cam-worker-error", width=160, height=90),
        fps=fps)
    clip4 = None
    deadline = time.time() + 10
    while time.time() < deadline:
        cur = store4.get(ev4.event_id)
        clips = [x for x in cur.detail.get("evidence", [])
                 if x.get("kind") == "clip"]
        if clips and clips[0].get("status") != "pending":
            clip4 = clips[0]
            break
        time.sleep(0.1)
    clips_module._encode_ppm_clip = original_encoder
    assert clip4 is not None, "编码器异常后片段仍处于 pending"
    assert clip4.get("status") == "failed", clip4
    assert clip4.get("error") == "worker_error:RuntimeError", clip4
    rec4.close()
    store4.close()
    print("evidence clip ok")


if __name__ == "__main__":
    main()
