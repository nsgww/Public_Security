"""VLM 异步复核：事件触发后调用本地 Qwen3VL 生成场景描述，低优先级队列。

边界：只读快照文件，不阻塞实时检测；失败/超时静默降级，事件仍保留人工复核入口。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from ..domain import Event, now_iso
from .store import EventStore


class VlmReviewer:
    """低优先级 VLM 复核队列。每次只处理一个任务，避免抢占检测资源。"""

    def __init__(self, store: EventStore, evidence_dir: str,
                 gguf: str = "", mmproj: str = "",
                 timeout_s: float = 120.0, max_tokens: int = 64,
                 enabled: bool = True):
        self.store = store
        self.evidence_dir = evidence_dir
        self.gguf = gguf
        self.mmproj = mmproj
        self.timeout_s = float(timeout_s)
        self.max_tokens = int(max_tokens)
        self.enabled = enabled and bool(gguf and mmproj
                                        and Path(gguf).exists()
                                        and Path(mmproj).exists())
        self._queue: queue.Queue = queue.Queue(maxsize=16)
        self._thread: threading.Thread | None = None
        if self.enabled:
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name="vlm-reviewer")
            self._thread.start()

    def submit(self, event_id: str, snapshot_path: str, prompt: str = "") -> bool:
        """事件快照入队复核；队列满或禁用时返回 False。"""
        if not self.enabled:
            return False
        try:
            self._queue.put_nowait((event_id, snapshot_path, prompt))
            return True
        except queue.Full:
            return False

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            event_id, snapshot_path, prompt = job
            result = self._review(event_id, snapshot_path, prompt)
            self._write_back(event_id, result)

    def _review(self, event_id: str, snapshot_path: str, prompt: str) -> dict:
        started = time.perf_counter()
        image_path = self._ensure_supported_image(snapshot_path)
        if not image_path:
            return {
                "status": "error",
                "error": "snapshot_conversion_failed",
                "elapsed_s": round(time.perf_counter() - started, 2),
            }
        if not prompt:
            prompt = ("请用一句话描述这张监控画面中的场景、主要目标和异常行为。"
                      "不要猜测，只描述可见内容。")
        cmd = [
            "llama-mtmd-cli", "-m", self.gguf, "--mmproj", self.mmproj,
            "--image", image_path,
            "-p", prompt,
            "-n", str(self.max_tokens), "-t", "4", "-tb", "4",
            "-c", "2048", "-b", "1024", "-ub", "256", "--temp", "0.2",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=self.timeout_s)
            elapsed = time.perf_counter() - started
            text = proc.stdout.strip()
            if proc.returncode != 0 or not text:
                return {
                    "status": "error",
                    "error": proc.stderr.strip()[-500:] or "vlm_empty_output",
                    "elapsed_s": round(elapsed, 2),
                }
            return {
                "status": "ok",
                "description": text,
                "elapsed_s": round(elapsed, 2),
                "model": Path(self.gguf).name,
            }
        except subprocess.TimeoutExpired:
            return {
                "status": "timeout",
                "error": f"vlm_timeout_{self.timeout_s}s",
                "elapsed_s": self.timeout_s,
            }
        except Exception as exc:
            return {
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "elapsed_s": round(time.perf_counter() - started, 2),
            }

    def _write_back(self, event_id: str, result: dict) -> None:
        ev = self.store.get(event_id)
        if ev is None:
            return
        ev.detail.setdefault("vlm_review", []).append({
            "ts": now_iso(),
            **result,
        })
        self.store.upsert(ev)

    def _ensure_supported_image(self, snapshot_path: str) -> str:
        """llama-mtmd-cli expects common image formats; convert PPM to JPEG."""
        source = Path(snapshot_path)
        if not source.exists():
            return ""
        if source.suffix.lower() in (".jpg", ".jpeg", ".png"):
            return str(source)
        target = source.with_suffix(".jpg")
        if target.exists():
            return str(target)
        try:
            import cv2
            image = cv2.imread(str(source), cv2.IMREAD_COLOR)
            if image is None:
                return ""
            if not cv2.imwrite(str(target), image,
                               [int(cv2.IMWRITE_JPEG_QUALITY), 80]):
                return ""
            return str(target)
        except Exception:
            return ""

    def close(self) -> None:
        if not self.enabled:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None:
            self._thread.join(timeout=5)
