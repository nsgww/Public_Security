"""Smoke 26: VLM 异步复核队列（禁用模式不阻塞、事件回写、超时降级）。"""
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.domain import EventStage, Frame, Severity  # noqa: E402
from k3edge.events import EventManager, EventStore, VlmReviewer  # noqa: E402
from k3edge.rules.engine import RuleHit  # noqa: E402


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="k3t26_"))
    store = EventStore(str(tmp / "events.db"))

    # 1. 禁用模式：不启动线程，提交返回 False
    vlm_off = VlmReviewer(store, str(tmp / "evidence"), enabled=False)
    assert vlm_off.enabled is False
    assert vlm_off.submit("e1", "/nonexistent.jpg") is False
    vlm_off.close()

    # 2. 启用但模型文件不存在：自动降级为禁用
    vlm_missing = VlmReviewer(
        store, str(tmp / "evidence"),
        gguf="/nonexistent/model.gguf",
        mmproj="/nonexistent/mmproj.gguf",
        enabled=True)
    assert vlm_missing.enabled is False
    vlm_missing.close()

    # 3. 模拟 VLM 复核：用 Python 解释器作为"模型"，调用后立即返回
    python_exe = sys.executable
    vlm = VlmReviewer(
        store, str(tmp / "evidence"),
        gguf=python_exe,
        mmproj=python_exe,
        enabled=True,
        timeout_s=2.0)
    vlm.enabled = True  # 文件存在即视为可用

    mgr = EventManager(store, str(tmp / "evidence"), "demo-site-01",
                       vlm_reviewer=vlm)
    img = np.zeros((90, 160, 3), dtype=np.uint8)
    frame = Frame(seq=0, ts=100.0, mono=100.0, image=img,
                  source_id="cam-vlm", width=160, height=90)
    hit = RuleHit("event_new", 100.0, Severity.WARN,
                  {"key": "VLM:1", "zone_id": "z1", "count": 1})
    ev = mgr.on_hit(hit, camera_id="cam-vlm", scenario="F01",
                    rule_version="f01-v1", model_version="blob-demo-1",
                    frame=frame, fps=10)
    assert ev is not None

    # 等 VLM 队列处理（/bin/echo 会立即返回空，触发 error 回写）
    deadline = time.time() + 5
    reviewed = False
    while time.time() < deadline:
        cur = store.get(ev.event_id)
        reviews = cur.detail.get("vlm_review", [])
        if reviews:
            reviewed = True
            assert reviews[0]["status"] in ("ok", "error", "timeout")
            assert "elapsed_s" in reviews[0]
            break
        time.sleep(0.1)
    assert reviewed, "VLM 复核结果未回写"

    vlm.close()
    store.close()
    print("vlm review ok")


if __name__ == "__main__":
    main()
