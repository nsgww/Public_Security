"""冒烟 11：事件证据短片（ffmpeg 异步截段 + SHA-256 + 事件回写）。"""
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.domain import Frame, Severity  # noqa: E402
from k3edge.events import ClipBuffer, ClipRecorder, EventManager, EventStore  # noqa: E402
from k3edge.rules.engine import RuleHit  # noqa: E402


def main() -> None:
    if shutil.which("ffmpeg") is None:
        print("evidence clip skipped (ffmpeg not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="k3t11_"))
    store = EventStore(str(tmp / "events.db"))
    buf = ClipBuffer(window_s=10, max_frames=120)
    rec = ClipRecorder(buf, str(tmp / "evidence"))
    mgr = EventManager(store, str(tmp / "evidence"), "demo-site-01",
                       clip_recorder=rec)

    fps = 10
    last = None
    for i in range(15):
        img = np.zeros((90, 160, 3), dtype=np.uint8)
        img[20:40, 10 + i * 8:30 + i * 8] = 220
        buf.push("cam-clip", 100.0 + i / fps, img)
        last = Frame(seq=i, ts=100.0 + i / fps, mono=i / fps, image=img,
                     source_id="cam-clip", width=160, height=90)

    hit = RuleHit("event_new", last.ts, Severity.WARN,
                  {"key": "CLIP:1", "zone_id": "z1", "count": 1})
    ev = mgr.on_hit(hit, camera_id="cam-clip", scenario="F01",
                    rule_version="f01-v1", model_version="blob-demo-1",
                    frame=last, fps=fps)
    assert ev is not None

    clip = None
    deadline = time.time() + 20
    while time.time() < deadline:
        cur = store.get(ev.event_id)
        clips = [x for x in cur.detail.get("evidence", []) if x.get("kind") == "clip"]
        if clips:
            clip = clips[0]
            break
        time.sleep(0.2)
    assert clip is not None, "20 秒内未生成事件短片"
    path = Path(clip["path"])
    assert path.exists() and path.suffix == ".mp4" and path.stat().st_size > 0
    assert len(clip["sha256"]) == 64
    assert clip["duration_s"] > 0.5, clip

    rec.close()
    store.close()
    print("evidence clip ok")


if __name__ == "__main__":
    main()
