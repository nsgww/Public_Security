"""Explicitly disconnected video source."""
from __future__ import annotations

import threading

from ..domain import Frame
from .base import FrameSource


class DisconnectedSource(FrameSource):
    can_retry = True

    def __init__(self, source_id: str, width: int = 704,
                 height: int = 576, fps: float = 10):
        self.source_id = source_id
        self.width = int(width)
        self.height = int(height)
        self.fps = float(fps)
        self._stop = threading.Event()

    def open(self) -> None:
        self._stop.clear()

    def read(self) -> Frame | None:
        self._stop.wait(0.25)
        return None

    def status(self) -> dict:
        return {
            "camera_id": self.source_id,
            "state": "disconnected",
            "fps": 0.0,
            "measured_fps": 0.0,
            "source": "none",
        }

    def close(self) -> None:
        self._stop.set()
