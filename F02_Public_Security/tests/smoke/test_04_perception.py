"""冒烟 04：检测与跟踪。"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config.models import CameraCfg, ScenarioCfg  # noqa: E402
from k3edge.domain import Detection, ObjClass  # noqa: E402
from k3edge.app import _build_tracker  # noqa: E402
from k3edge.ingestion.synthetic import SyntheticSource  # noqa: E402
from k3edge.perception.detector import BlobDetector  # noqa: E402
from k3edge.perception.onnx_yolo import _raw_yolo_arrays  # noqa: E402
from k3edge.perception.tracker import CentroidTracker  # noqa: E402


def _frames(scene: str, upto: int, w: int = 640, h: int = 360):
    src = SyntheticSource("cam-t", scene, width=w, height=h, fps=10)
    src.open()
    out = []
    for _ in range(upto + 1):
        f = src.read()
        assert f is not None
        out.append(f)
    return out


def main() -> None:
    single = np.zeros((1, 84, 10), dtype=np.float32)
    single[0, 0, 0] = 320
    single[0, 1, 0] = 240
    single[0, 2, 0] = 40
    single[0, 3, 0] = 80
    single[0, 4, 0] = 0.9
    boxes, scores = _raw_yolo_arrays([single])
    assert boxes.shape == (10, 4), boxes.shape
    assert scores.shape == (10, 80), scores.shape
    assert abs(float(scores[0, 0]) - 0.9) < 1e-6, scores[0, 0]

    boxes, scores = _raw_yolo_arrays([
        np.zeros((1, 4, 10), dtype=np.float32),
        single[:, 4:, :],
    ])
    assert boxes.shape == (10, 4), boxes.shape
    assert scores.shape == (10, 80), scores.shape
    assert abs(float(scores[0, 0]) - 0.9) < 1e-6, scores[0, 0]

    human_scores = np.zeros((1, 1, 10), dtype=np.float32)
    human_scores[0, 0, 0] = 0.82
    boxes, scores = _raw_yolo_arrays([
        np.zeros((1, 4, 10), dtype=np.float32), human_scores])
    assert boxes.shape == (10, 4), boxes.shape
    assert scores.shape == (10, 1), scores.shape
    assert abs(float(scores[0, 0]) - 0.82) < 1e-6, scores[0, 0]

    det = BlobDetector()

    # 检测数量：f01 在 t=5s 时 10 名行人全部在场
    frames = _frames("f01_gathering", 50)
    dets = det.detect(frames[50].image)
    persons = [d for d in dets if d.cls is ObjClass.PERSON]
    assert len(persons) == 10, f"期望 10 人，检出 {len(persons)}"
    assert all(0.0 <= d.x <= 1.0 and 0.0 <= d.y <= 1.0 for d in dets)
    # 脚点在框底边中点
    d0 = persons[0]
    fx, fy = d0.foot
    assert abs(fx - (d0.x + d0.w / 2)) < 1e-9 and abs(fy - (d0.y + d0.h)) < 1e-9

    # 车辆面积分类：f04 在 t=10s 时 3 辆车全部判为 vehicle
    frames4 = _frames("f04_junction", 100)
    dets4 = det.detect(frames4[100].image)
    vehicles = [d for d in dets4 if d.cls is ObjClass.VEHICLE]
    assert len(vehicles) == 3, f"期望 3 车，检出 {len(vehicles)}（共 {len(dets4)} 个目标）"

    # 跟踪 ID 跨帧稳定：连续 60 帧（t=0..5.9s）期间在场演员的 ID 不跳变
    frames60 = _frames("f01_gathering", 59)
    trk = CentroidTracker(min_hits=2)
    ids_by_frame = []
    for f in frames60:
        tracks = trk.update(f.ts, det.detect(f.image))
        ids_by_frame.append({t.track_id for t in tracks})
    # t=5s 时 10 人全部确认在场
    assert len(ids_by_frame[50]) == 10, f"确认轨迹数 {len(ids_by_frame[50])} != 10"
    # 第 40 帧已在场的轨迹，到第 59 帧 ID 保持不变
    stable = ids_by_frame[40] & ids_by_frame[59]
    assert len(stable) == len(ids_by_frame[40]) == 10, \
        f"轨迹 ID 不稳定: f40={sorted(ids_by_frame[40])} f59={sorted(ids_by_frame[59])}"
    # 单帧误检不产生确认轨迹：min_hits=2 时空帧后的孤立亮斑不输出
    trk2 = CentroidTracker(min_hits=2)
    empty = det.detect(frames[0].image)
    assert trk2.update(frames[0].ts, empty) == []

    # F02 按遮挡宽限配置延长轨迹保留，并仅向规则提供 coast 轨迹。
    f02_tracker = _build_tracker(
        CameraCfg("cam-f02", "synthetic", fps=10),
        [ScenarioCfg("F02", "cam-f02", "test",
                     params={"occlusion_grace_s": 0.8})])
    assert f02_tracker.max_coast == 9
    point = Detection(cls=ObjClass.PERSON, conf=0.9,
                      x=0.2, y=0.2, w=0.04, h=0.08)
    assert f02_tracker.update(0.0, [point]) == []
    observed = f02_tracker.update(0.1, [point])
    assert len(observed) == 1
    coasting = f02_tracker.update(0.2, [], include_coasting=True)
    assert len(coasting) == 1 and coasting[0].coast == 1
    assert f02_tracker.update(0.3, []) == []

    print("perception ok")


if __name__ == "__main__":
    main()
