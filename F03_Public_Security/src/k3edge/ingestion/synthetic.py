"""合成场景帧源：无摄像机也能演示与回归。

场景 = 一组带关键帧脚本的"演员"（人/车），渲染为暗背景上的亮斑。
检测器只看到这些像素，不知道脚本——链路是真实的"帧→检测→跟踪"。
场景脚本同时充当测试夹具与验收回放素材的占位。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..domain import Frame, ObjClass
from .base import FrameSource

BG = 30
VALUES = {ObjClass.PERSON: 200, ObjClass.NON_MOTOR: 180, ObjClass.VEHICLE: 150}


@dataclass
class ActorSpec:
    cls: ObjClass
    radius: float                              # 归一化半径（相对画面宽度）
    keys: list[tuple[float, float, float]]     # (t秒, x, y) 归一化中心

    def pos(self, t: float) -> tuple[float, float] | None:
        if t < self.keys[0][0] or t > self.keys[-1][0]:
            return None
        for i in range(1, len(self.keys)):
            t0, x0, y0 = self.keys[i - 1]
            t1, x1, y1 = self.keys[i]
            if t <= t1:
                r = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
                return (x0 + (x1 - x0) * r, y0 + (y1 - y0) * r)
        return self.keys[-1][1], self.keys[-1][2]


# ---------------- 场景脚本 ----------------

def scene_f01_gathering() -> tuple[list[ActorSpec], float]:
    """10 人陆续进入监测区(0.2-0.8, 0.3-0.9)聚集，停留后散去。时长 20s。"""
    actors = []
    for i in range(10):
        tx = 0.30 + (i % 5) * 0.10
        ty = 0.34 + i * 0.058   # 每人独立纵向通道(间距>跟踪关联距离)，避免粘连与串轨
        t_in = 1.0 + i * 0.4          # 第 5 人 ~2.6s 到齐，第 8 人 ~3.8s
        t_out = 12.0 + i * 0.3
        actors.append(ActorSpec(ObjClass.PERSON, 0.012, [
            (0.0, -0.05, ty), (t_in, tx, ty), (t_out, tx, ty), (t_out + 2.5, 1.05, ty),
        ]))
    return actors, 20.0


def scene_f04_junction() -> tuple[list[ActorSpec], float]:
    """3 辆车从右侧进入东进口检测区(0.55-0.85, 0.35-0.65)排队，放行后离开。时长 22s。"""
    specs = [(1.0, 0.72, 0.50), (2.2, 0.80, 0.55), (3.6, 0.87, 0.45)]
    actors = []
    for i, (t_arr, x, y) in enumerate(specs):
        t_leave = 15.0 + i * 1.2      # 模拟器服务后驶离
        actors.append(ActorSpec(ObjClass.VEHICLE, 0.024, [
            (0.0, 1.10, y), (t_arr, x, y), (t_leave, x, y), (t_leave + 2.0, -0.10, y),
        ]))
    return actors, 22.0


def scene_f02_fence() -> tuple[list[ActorSpec], float]:
    """三人：翻越(A侧→带→B侧)、走合法开口、入带折返。时长 10s。"""
    climber = ActorSpec(ObjClass.PERSON, 0.012, [
        (0.0, 0.20, 0.50), (2.0, 0.30, 0.50), (3.5, 0.50, 0.50),
        (5.5, 0.75, 0.50), (8.0, 0.80, 0.50),
    ])
    walker = ActorSpec(ObjClass.PERSON, 0.012, [
        (0.0, 0.20, 0.05), (2.0, 0.35, 0.05), (4.0, 0.50, 0.05),
        (6.0, 0.75, 0.05), (8.0, 0.80, 0.05),
    ])
    abort = ActorSpec(ObjClass.PERSON, 0.012, [
        (0.0, 0.25, 0.60), (2.0, 0.35, 0.60), (3.5, 0.50, 0.60),
        (5.0, 0.30, 0.60), (8.0, 0.25, 0.60),
    ])
    return [climber, walker, abort], 10.0


def scene_f03_school() -> tuple[list[ActorSpec], float]:
    """4 名行人候行后进入斑马线；1 辆抢行车越停止线，1 辆停车礼让。时长 14s。"""
    actors = []
    for i in range(4):
        wx = 0.14 + (i % 2) * 0.08
        wy = 0.68 + (i // 2) * 0.12
        t_go = 5.0 + i * 0.5
        actors.append(ActorSpec(ObjClass.PERSON, 0.012, [
            (0.0, wx, wy), (t_go, wx, wy), (t_go + 3.0, 0.50, 0.30 + i * 0.1),
            (t_go + 6.0, 0.85, 0.30 + i * 0.1),
        ]))
    # 抢行车辆：行人正在斑马线时由右向左越过停止线(x=0.78)
    actors.append(ActorSpec(ObjClass.VEHICLE, 0.030, [
        (4.0, 1.10, 0.70), (7.0, 0.88, 0.70), (8.6, 0.60, 0.70),
        (10.0, 0.20, 0.70), (11.5, -0.10, 0.70),
    ]))
    # 礼让车辆：停在停止线前等待，行人清空后驶离
    actors.append(ActorSpec(ObjClass.VEHICLE, 0.030, [
        (4.0, 1.10, 0.90), (6.0, 0.90, 0.90), (12.5, 0.90, 0.90),
        (14.0, 1.10, 0.90),
    ]))
    return actors, 14.0


SCENES = {
    "f01_gathering": scene_f01_gathering,
    "f04_junction": scene_f04_junction,
    "f02_fence": scene_f02_fence,
    "f03_school": scene_f03_school,
}


def list_scenes() -> list[str]:
    return sorted(SCENES)


# ---------------- 帧源 ----------------

class SyntheticSource(FrameSource):
    def __init__(self, source_id: str, scene: str, width: int = 640, height: int = 360,
                 fps: int = 10, t0: float = 1_700_000_000.0, loop: bool = False):
        if scene not in SCENES:
            raise ValueError(f"未知合成场景: {scene}，可选 {list_scenes()}")
        self.source_id = source_id
        self.width, self.height, self.fps = width, height, fps
        self.t0 = t0
        self.loop = loop
        self.actors, self.duration = SCENES[scene]()
        self.seq = 0
        self._exhausted = False
        ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
        self._ys, self._xs = ys, xs

    def open(self) -> None:
        self.seq = 0
        self._exhausted = False

    def read(self) -> Frame | None:
        t = self.seq / self.fps
        if t > self.duration:
            if self.loop:
                self.seq = 0
                t = 0.0
            else:
                self._exhausted = True
                return None
        img = np.full((self.height, self.width, 3), BG, dtype=np.uint8)
        for a in self.actors:
            p = a.pos(t)
            if p is None:
                continue
            cx, cy = p[0] * self.width, p[1] * self.height
            r = a.radius * self.width
            mask = (self._xs - cx) ** 2 + (self._ys - cy) ** 2 <= r * r
            img[mask] = VALUES[a.cls]
        ts = self.t0 + t
        frame = Frame(seq=self.seq, ts=ts, mono=t, image=img,
                      source_id=self.source_id, width=self.width, height=self.height)
        self.seq += 1
        return frame

    def close(self) -> None:
        pass

    def status(self) -> dict:
        state = "exhausted" if self._exhausted else "ok"
        return {"camera_id": self.source_id, "state": state, "fps": float(self.fps),
                "scene_duration_s": self.duration}
