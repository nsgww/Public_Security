"""冒烟 03：合成帧源。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.ingestion.synthetic import SyntheticSource, list_scenes  # noqa: E402
from k3edge.ingestion.disconnected import DisconnectedSource  # noqa: E402


def _read_to(src: SyntheticSource, seq: int):
    frame = None
    for _ in range(seq + 1):
        frame = src.read()
    return frame


def main() -> None:
    assert set(list_scenes()) == {"f01_gathering", "f02_fence",
                                  "f03_school", "f04_junction"}

    # 出帧尺寸 / 类型 / 时间戳
    src = SyntheticSource("cam-t", "f01_gathering", width=640, height=360, fps=10)
    src.open()
    f0 = src.read()
    assert f0 is not None and f0.seq == 0
    assert f0.image.shape == (360, 640, 3) and f0.image.dtype.name == "uint8"
    assert f0.width == 640 and f0.height == 360
    f1 = src.read()
    assert f1.seq == 1 and abs((f1.ts - f0.ts) - 0.1) < 1e-6
    assert f1.mono > f0.mono

    # 演员按脚本出现：t=0 时演员在场外（x=-0.05），监测区内应为空
    import numpy as np
    bright0 = int((f0.image.mean(axis=2) > 60).sum())
    assert bright0 == 0, f"t=0 不应有亮斑，实际 {bright0} 像素"
    # t=5s（seq=50）：10 名演员已全部进入监测区
    f50 = _read_to(src, 50)
    bright50 = int((f50.image.mean(axis=2) > 60).sum())
    assert bright50 > 1000, f"t=5s 亮斑像素 {bright50} 异常"
    # 演员位置与脚本一致（第一个演员 t=5 时在 (0.30,0.36) 附近）
    cx, cy = int(0.30 * 640), int(0.36 * 360)
    patch = f50.image[cy - 4:cy + 4, cx - 4:cx + 4]
    assert float(patch.mean()) > 100, "演员未出现在脚本位置"
    assert src.status()["state"] == "ok"

    # 源耗尽：f02 场景 10s@10fps = 100 帧
    src2 = SyntheticSource("cam-t2", "f02_fence", width=320, height=180, fps=10)
    src2.open()
    n = 0
    while src2.read() is not None:
        n += 1
        assert n < 1000
    assert n == 101, f"f02 应出 101 帧(含 t=0)，实际 {n}"
    assert src2.status()["state"] == "exhausted"
    src2.close()

    # 循环模式不耗尽
    src3 = SyntheticSource("cam-t3", "f04_junction", width=160, height=90,
                           fps=10, loop=True)
    src3.open()
    for _ in range(500):
        assert src3.read() is not None
    assert src3.status()["state"] == "ok"

    # F04 车辆演员：t=10s 时 3 辆车都在检测区附近
    src4 = SyntheticSource("cam-t4", "f04_junction", width=640, height=360, fps=10)
    src4.open()
    f100 = _read_to(src4, 100)
    gray = f100.image.mean(axis=2)
    assert int((gray > 60).sum()) > 1500, "t=10s 车辆亮斑异常"

    src5 = DisconnectedSource("cam-off", width=704, height=576, fps=10)
    src5.open()
    assert src5.read() is None
    assert src5.status()["state"] == "disconnected"
    assert src5.status()["source"] == "none"
    src5.close()

    print("ingestion ok")


if __name__ == "__main__":
    main()
