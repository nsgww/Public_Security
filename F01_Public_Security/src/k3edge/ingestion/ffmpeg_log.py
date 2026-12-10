"""Capture FFmpeg stderr without allowing the pipe to block."""
from __future__ import annotations

import collections
import threading


class FfmpegLogCapture:
    def __init__(self, name: str, max_lines: int = 20):
        self.name = name
        self._lines = collections.deque(maxlen=max_lines)
        self._thread: threading.Thread | None = None
        self._proc = None

    def attach(self, proc) -> None:
        self._proc = proc
        if proc is None or proc.stderr is None:
            return
        self._thread = threading.Thread(
            target=self._reader_loop, args=(proc,),
            daemon=True, name=f"ffmpeg-log-{self.name}")
        self._thread.start()

    def _reader_loop(self, proc) -> None:
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                self._lines.append(line)
                print(f"[ffmpeg:{self.name}] {line}", flush=True)
        except (OSError, ValueError):
            pass

    def close(self, proc=None) -> None:
        proc = proc or self._proc
        if proc is not None and proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        self._proc = None

    def snapshot(self) -> list[str]:
        return list(self._lines)
