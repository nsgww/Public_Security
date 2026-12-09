"""低算力视频质量监测，仅依赖 numpy。"""
from __future__ import annotations

import threading
import time
import numpy as np


class VideoQualityMonitor:
    """检测冻结、曝光、模糊和全画面镜头遮挡。

    score 均为 0..1，越高越异常。遮挡只使用全画面统计，不把人物/车辆等
    局部业务遮挡判为镜头遮挡。
    """

    NAMES = ("frozen", "overexposed", "underexposed", "blurred", "covered")

    def __init__(self, enter_frames: int = 3, exit_frames: int = 3,
                 min_duration_s: float = 0.0,
                 thresholds: dict | None = None):
        defaults = {
            "frozen": (0.96, 0.75), "overexposed": (0.85, 0.70),
            "underexposed": (0.85, 0.70), "blurred": (0.82, 0.65),
            "covered": (0.90, 0.70),
        }
        defaults.update(thresholds or {})
        self.thresholds = defaults
        self.enter_frames = max(1, int(enter_frames))
        self.exit_frames = max(1, int(exit_frames))
        self.min_duration_s = max(0.0, float(min_duration_s))
        self._states = {
            n: {"state": False, "score": 0.0, "since": None,
                "updated_at": None, "_enter": 0, "_exit": 0, "_candidate": None}
            for n in self.NAMES
        }
        self._previous = None
        self._lock = threading.Lock()

    @staticmethod
    def _gray(frame) -> np.ndarray:
        arr = np.asarray(frame)
        if arr.ndim == 3:
            arr = arr[..., :3].astype(np.float32).mean(axis=2)
        elif arr.ndim == 2:
            arr = arr.astype(np.float32)
        else:
            raise ValueError("frame must be HxW or HxWxC")
        # 采样到约 160x90，限制 CPU 和内存带宽。
        sy, sx = max(1, arr.shape[0] // 90), max(1, arr.shape[1] // 160)
        return arr[::sy, ::sx]

    def update(self, frame, wall_ts: float | None = None) -> dict:
        now = time.time() if wall_ts is None else float(wall_ts)
        gray = self._gray(frame)
        mean = float(gray.mean())
        bright = float(np.mean(gray >= 245))
        dark = float(np.mean(gray <= 12))
        dx = np.abs(np.diff(gray, axis=1))
        dy = np.abs(np.diff(gray, axis=0))
        gradient = (float(dx.mean()) + float(dy.mean())) / 2.0
        spread = float(np.percentile(gray, 95) - np.percentile(gray, 5))

        over = min(1.0, 0.65 * bright + 0.35 * max(0.0, (mean - 210) / 45))
        under = min(1.0, 0.65 * dark + 0.35 * max(0.0, (45 - mean) / 45))
        blur = max(0.0, min(1.0, (12.0 - gradient) / 12.0))
        # 仅当几乎整个画面低动态、低纹理且极暗/极亮时才判镜头遮挡。
        uniform = max(0.0, min(1.0, (18.0 - spread) / 18.0))
        textureless = max(0.0, min(1.0, (4.0 - gradient) / 4.0))
        extreme = max(dark, bright)
        covered = uniform * textureless * extreme
        frozen = 0.0
        if self._previous is not None and self._previous.shape == gray.shape:
            delta = float(np.mean(np.abs(gray - self._previous)))
            frozen = max(0.0, min(1.0, (1.5 - delta) / 1.5))
        self._previous = gray.copy()
        scores = dict(zip(self.NAMES, (frozen, over, under, blur, covered)))

        with self._lock:
            for name, score in scores.items():
                self._advance(name, score, now)
            return self._snapshot_unlocked()

    observe = update

    def _advance(self, name: str, score: float, now: float) -> None:
        item = self._states[name]
        item["score"], item["updated_at"] = round(float(score), 4), now
        enter, leave = self.thresholds[name]
        if not item["state"]:
            if score >= enter:
                item["_enter"] += 1
                item["_candidate"] = item["_candidate"] or now
                if (item["_enter"] >= self.enter_frames and
                        now - item["_candidate"] >= self.min_duration_s):
                    item["state"], item["since"] = True, item["_candidate"]
                    item["_exit"] = 0
            else:
                item["_enter"], item["_candidate"] = 0, None
        elif score <= leave:
            item["_exit"] += 1
            if item["_exit"] >= self.exit_frames:
                item["state"], item["since"] = False, None
                item["_enter"] = item["_exit"] = 0
                item["_candidate"] = None
        else:
            item["_exit"] = 0

    def _snapshot_unlocked(self) -> dict:
        result = {
            name: {k: item[k] for k in ("state", "score", "since", "updated_at")}
            for name, item in self._states.items()
        }
        result["overall"] = {
            "state": any(x["state"] for x in result.values()),
            "issues": [n for n in self.NAMES if result[n]["state"]],
            "score": max((result[n]["score"] for n in self.NAMES), default=0.0),
        }
        return result

    def snapshot(self) -> dict:
        with self._lock:
            return self._snapshot_unlocked()
