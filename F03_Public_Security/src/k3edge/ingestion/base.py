"""帧源接口。

边界：帧源只负责"按时间顺序给出带时间戳的帧"，
不做分析、不存录像；状态上报供 platform.health 采集。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from ..domain import Frame


class FrameSource(ABC):
    source_id: str
    width: int
    height: int
    fps: int

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def read(self) -> Frame | None:
        """返回下一帧；源耗尽或断流返回 None。"""

    @abstractmethod
    def close(self) -> None: ...

    def status(self) -> dict:
        """健康状态：ok / exhausted / error。"""
        return {"camera_id": self.source_id, "state": "ok", "fps": float(self.fps)}
