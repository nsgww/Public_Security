"""冒烟 15：RTSP 不可达时的退避重连状态（不依赖真实摄像机）。"""
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.ingestion.rtsp import RtspSource  # noqa: E402


def main() -> None:
    if shutil.which("ffmpeg") is None:
        print("rtsp backoff skipped (ffmpeg not installed)")
        return
    src = RtspSource("cam-bad", "rtsp://127.0.0.1:9/live",
                     width=160, height=90, fps=4, connect_timeout_s=1.0)
    src.open()
    t0 = time.monotonic()
    deadline = t0 + 12
    while time.monotonic() < deadline:
        assert src.read() is None, "不可达地址不应返回帧"
        if src.status()["reconnects"] >= 1:
            break
        time.sleep(0.1)
    first = time.monotonic() - t0
    st = src.status()
    assert st["state"] == "reconnecting", st
    assert st["reconnects"] >= 1, st
    assert first < 10, f"首次失败耗时过长: {first:.1f}s"
    t1 = time.monotonic()
    assert src.read() is None
    assert time.monotonic() - t1 < 0.5, "退避等待期间应立即返回 None"
    src.close()
    print(f"rtsp backoff ok (first failure {first:.1f}s)")


if __name__ == "__main__":
    main()
