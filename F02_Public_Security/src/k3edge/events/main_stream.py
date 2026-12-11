"""主码流原码滚动录像与事件证据拼接。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit, urlunsplit


@dataclass(frozen=True)
class Segment:
    path: str
    start_ts: float
    end_ts: float
    size: int = 0


def _safe_leaf(value: str) -> str:
    value = str(value)
    if not value or value in (".", "..") or Path(value).name != value:
        raise ValueError("identifier must be a safe path component")
    if any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in value):
        raise ValueError("identifier contains unsafe characters")
    return value


class MainStreamRecorder:
    """用 ffmpeg stream-copy 写固定时长分段；失败不抛到推理链路。"""

    def __init__(self, rtsp_uri: str, output_dir: str, camera_id: str,
                 segment_s: float = 2.0, ffmpeg: str = "ffmpeg",
                 probe: dict | None = None, segment_cb=None):
        self.rtsp_uri = str(rtsp_uri)
        self.root = Path(output_dir).resolve()
        self.camera_id = _safe_leaf(camera_id)
        self.segment_s = max(0.5, float(segment_s))
        self.ffmpeg = ffmpeg
        self.probe = dict(probe or {})
        self.segment_cb = segment_cb
        self.directory = self.root / self.camera_id
        self.index_path = self.directory / "segments.jsonl"
        self._segments: list[Segment] = []
        self._proc = None
        self._lock = threading.RLock()
        self._error = ""
        self._started_at = None
        self._stop = threading.Event()
        self._monitor: threading.Thread | None = None
        self._indexed_paths: set[str] = set()
        self._load_index()

    def ffmpeg_command(self) -> list[str]:
        pattern = str(self.directory / "segment-%Y%m%dT%H%M%S.ts")
        return [
            self.ffmpeg, "-nostdin", "-v", "error", "-rtsp_transport", "tcp",
            "-i", self.rtsp_uri, "-map", "0:v:0", "-an", "-c", "copy",
            "-f", "segment", "-segment_time", f"{self.segment_s:g}",
            "-reset_timestamps", "1", "-strftime", "1", pattern,
        ]

    def start(self) -> dict:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return {"ok": True, **self.status()}
            if shutil.which(self.ffmpeg) is None:
                self._error = "ffmpeg_unavailable"
                return {"ok": False, "reason": self._error, **self.status()}
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                self._proc = subprocess.Popen(
                    self.ffmpeg_command(), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                self._started_at, self._error = time.time(), ""
                self._stop.clear()
                self._monitor = threading.Thread(
                    target=self._monitor_segments, daemon=True,
                    name=f"main-recorder-{self.camera_id}")
                self._monitor.start()
                return {"ok": True, **self.status()}
            except OSError as exc:
                self._proc = None
                self._error = f"start_failed:{type(exc).__name__}"
                return {"ok": False, "reason": self._error, **self.status()}

    def add_segment(self, path: str, start_ts: float,
                    end_ts: float, size: int | None = None) -> Segment:
        """登记已完成分段；也供录像监控线程/测试注入。"""
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.directory / candidate
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.directory.resolve())
        except ValueError as exc:
            raise ValueError("segment path escapes recorder directory") from exc
        seg = Segment(str(resolved), float(start_ts), float(end_ts),
                      int(size if size is not None else
                          (resolved.stat().st_size if resolved.exists() else 0)))
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._segments.append(seg)
            self._segments.sort(key=lambda x: x.start_ts)
            self._indexed_paths.add(str(resolved))
            with self.index_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(asdict(seg), ensure_ascii=False) + "\n")
        if callable(self.segment_cb):
            try:
                self.segment_cb(seg, time.monotonic())
            except Exception:
                pass
        return seg

    def select_segments(self, start_ts: float, end_ts: float) -> list[Segment]:
        with self._lock:
            return [s for s in self._segments
                    if s.end_ts >= float(start_ts) and s.start_ts <= float(end_ts)]

    def _load_index(self) -> None:
        if not self.index_path.exists():
            return
        try:
            for line in self.index_path.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                segment = Segment(**item)
                self._segments.append(segment)
                self._indexed_paths.add(str(Path(segment.path).resolve()))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            self._error = "index_invalid"

    def _monitor_segments(self) -> None:
        """Index completed segments; the newest file is left open by ffmpeg."""
        while not self._stop.wait(0.5):
            self._scan_segments(final=False)
        self._scan_segments(final=True)

    def _scan_segments(self, final: bool) -> None:
        try:
            files = sorted(
                self.directory.glob("segment-*.ts"),
                key=lambda item: item.stat().st_mtime)
        except OSError:
            return
        completed = files if final else files[:-1]
        for index, path in enumerate(completed):
            resolved = str(path.resolve())
            if resolved in self._indexed_paths:
                continue
            try:
                stamp = path.stem.removeprefix("segment-")
                start = datetime.strptime(
                    stamp, "%Y%m%dT%H%M%S").astimezone().timestamp()
                next_start = None
                if index + 1 < len(files):
                    next_stamp = files[index + 1].stem.removeprefix("segment-")
                    next_start = datetime.strptime(
                        next_stamp, "%Y%m%dT%H%M%S").astimezone().timestamp()
                self.add_segment(
                    resolved, start,
                    next_start if next_start and next_start > start
                    else start + self.segment_s,
                    path.stat().st_size)
            except (OSError, ValueError):
                continue

    def status(self) -> dict:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            if self._proc is not None and not running and not self._error:
                self._error = f"ffmpeg_exit_{self._proc.poll()}"
            return {
                "running": running, "error": self._error,
                "bitrate": self.probe.get("bitrate"),
                "codec": self.probe.get("codec"),
                "segment_s": self.segment_s, "segments": len(self._segments),
                "started_at": self._started_at,
            }

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        if self._monitor is not None:
            self._monitor.join(timeout=2)
            self._monitor = None


class EventClipAssembler:
    """按事件墙钟窗口选择分段并无损拼接。"""

    def __init__(self, recorder: MainStreamRecorder, evidence_dir: str,
                 pre_s: float = 10.0, post_s: float = 20.0,
                 ffmpeg: str = "ffmpeg"):
        self.recorder = recorder
        self.root = Path(evidence_dir).resolve()
        self.pre_s, self.post_s = float(pre_s), float(post_s)
        self.ffmpeg = ffmpeg
        self._lock = threading.Lock()

    def assemble(self, event_id: str, event_wall_ts: float,
                 clock_status: dict | None = None, tag: str = "new") -> dict:
        try:
            event_id = _safe_leaf(event_id)
        except ValueError:
            return {"ok": False, "reason": "unsafe_event_id"}
        clock = clock_status or {}
        if clock and (not clock.get("calibrated", False) or
                      not clock.get("within_limit", False)):
            return {"ok": False, "reason": "clock_alignment_unavailable"}
        if shutil.which(self.ffmpeg) is None:
            return {"ok": False, "reason": "ffmpeg_unavailable"}
        start, end = event_wall_ts - self.pre_s, event_wall_ts + self.post_s
        segments = self.recorder.select_segments(start, end)
        if not segments:
            return {"ok": False, "reason": "main_stream_unavailable",
                    "window": [start, end]}
        available = sorted(
            (s for s in segments if Path(s.path).is_file()),
            key=lambda segment: (segment.start_ts, segment.end_ts))
        missing = [s.path for s in segments if not Path(s.path).is_file()]
        if not available:
            return {"ok": False, "reason": "segment_missing",
                    "missing": missing, "window": [start, end]}
        tolerance = 0.05
        actual_start = min(s.start_ts for s in available)
        actual_end = max(s.end_ts for s in available)
        temporal_gaps = []
        covered_until = available[0].end_ts
        for segment in available[1:]:
            if segment.start_ts > covered_until + tolerance:
                temporal_gaps.append([covered_until, segment.start_ts])
            covered_until = max(covered_until, segment.end_ts)
        complete = (
            not missing
            and actual_start <= start + tolerance
            and actual_end >= end - tolerance
            and not temporal_gaps)
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            tag = _safe_leaf(tag)
            output = (
                self.root / f"{event_id}.{tag}.raw.mp4").resolve()
            listing = (
                self.root / f".{event_id}.{tag}.raw.concat.txt").resolve()
            try:
                lines = ["file " + self._quote_concat(Path(s.path).resolve())
                         for s in available]
                listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
                cmd = [self.ffmpeg, "-nostdin", "-y", "-v", "error",
                       "-f", "concat", "-safe", "0", "-i", str(listing),
                       "-c", "copy", str(output)]
                result = subprocess.run(cmd, capture_output=True, timeout=120)
                if result.returncode != 0:
                    return {"ok": False, "reason": "concat_failed",
                            "returncode": result.returncode}
                return {"ok": True, "path": str(output),
                        "segments": len(available), "window": [start, end],
                        "actual": [actual_start, actual_end],
                        "status": "ready" if complete else "truncated",
                        "missing": missing, "gaps": temporal_gaps}
            except (OSError, subprocess.TimeoutExpired) as exc:
                return {"ok": False, "reason": f"concat_error:{type(exc).__name__}"}
            finally:
                try:
                    listing.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _quote_concat(path: Path) -> str:
        # concat demuxer 使用单引号；反斜杠同时转义，兼容 Windows 路径。
        text = str(path).replace("\\", "/").replace("'", "'\\''")
        return f"'{text}'"

    def close(self) -> None:
        """保留统一生命周期接口；assembler 本身不持有子进程。"""


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(
        timespec="milliseconds")


def _public_uri(uri: str) -> str:
    try:
        parsed = urlsplit(uri)
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port else host
        return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    except ValueError:
        return ""


class DualStreamClipRecorder:
    """每个任务生成 privacy fallback，并在可用时生成 raw 主码流证据。"""

    def __init__(self, evidence_dir: str, fallback=None,
                 pre_s: float = 10.0, post_s: float = 20.0,
                 privacy_evidence: bool = False):
        self.evidence_dir = evidence_dir
        self.fallback = fallback
        self.pre_s, self.post_s = float(pre_s), float(post_s)
        self.privacy_evidence = bool(privacy_evidence)
        self.enabled = True
        self.disabled_reason = ""
        self._routes: dict[str, tuple[MainStreamRecorder, EventClipAssembler,
                                     object | None]] = {}
        self._queue: queue.Queue = queue.Queue(maxsize=32)
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="main-stream-evidence")
        self._thread.start()

    def add_camera(self, camera_id: str, uri: str, record_dir: str,
                   clock_aligner=None, segment_s: float = 2.0) -> dict:
        previous = self._routes.pop(camera_id, None)
        if previous is not None:
            previous[1].close()
            previous[0].close()
        recorder = MainStreamRecorder(
            uri, record_dir, camera_id, segment_s=segment_s,
            segment_cb=(
                (lambda segment, arrival, aligner=clock_aligner:
                 aligner.update("main", segment.end_ts, arrival))
                if clock_aligner is not None else None))
        assembler = EventClipAssembler(
            recorder, self.evidence_dir, self.pre_s, self.post_s)
        self._routes[camera_id] = (recorder, assembler, clock_aligner)
        return recorder.start()

    def status(self, camera_id: str) -> dict:
        route = self._routes.get(camera_id)
        if route is None:
            return {
                "configured": False, "running": False,
                "evidence_route": "fallback",
            }
        recorder, _, aligner = route
        result = {"configured": True, **recorder.status()}
        result["clock"] = (
            aligner.snapshot() if aligner is not None else {
                "calibrated": False, "within_limit": False})
        result["evidence_route"] = "privacy_and_raw"
        return result

    def remove_camera(self, camera_id: str) -> None:
        previous = self._routes.pop(camera_id, None)
        if previous is not None:
            previous[1].close()
            previous[0].close()

    def submit(self, camera_id: str, event_id: str, tag: str, fps: float,
               trigger_ts: float | None = None, done_cb=None,
               source_uri: str = "") -> bool:
        privacy_submitted = self._fallback(
            camera_id, event_id, tag, fps, trigger_ts, done_cb, source_uri)
        route = self._routes.get(camera_id)
        if route is None or trigger_ts is None:
            self._done(done_cb, (
                event_id, tag, "", "", 0.0, True,
                _iso(trigger_ts - self.pre_s) if trigger_ts else "",
                _iso(trigger_ts + self.post_s) if trigger_ts else "",
                source_uri, "missing", "main_stream_unavailable", "", ""),
                "raw")
            return privacy_submitted
        try:
            self._queue.put_nowait((
                camera_id, event_id, tag, fps, trigger_ts, done_cb, source_uri))
            return True
        except queue.Full:
            self._done(done_cb, (
                event_id, tag, "", "", 0.0, True,
                _iso(trigger_ts - self.pre_s), _iso(trigger_ts + self.post_s),
                source_uri, "missing", "raw_queue_full", "", ""), "raw")
            return privacy_submitted

    def _fallback(self, camera_id, event_id, tag, fps, trigger_ts,
                  done_cb, source_uri) -> bool:
        if self.fallback is None:
            return False
        try:
            return self.fallback.submit(
                camera_id, event_id, tag, fps, trigger_ts=trigger_ts,
                done_cb=done_cb, source_uri=source_uri, variant="privacy")
        except TypeError as exc:
            if "source_uri" not in str(exc) and "variant" not in str(exc):
                raise
            try:
                return self.fallback.submit(
                    camera_id, event_id, tag, fps, trigger_ts=trigger_ts,
                    done_cb=done_cb, source_uri=source_uri)
            except TypeError as nested:
                if "source_uri" not in str(nested):
                    raise
                return self.fallback.submit(
                    camera_id, event_id, tag, fps, trigger_ts=trigger_ts,
                    done_cb=done_cb)

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            camera_id, event_id, tag, fps, trigger_ts, done_cb, source_uri = job
            wait_s = max(0.0, trigger_ts + self.post_s - time.time())
            if wait_s:
                time.sleep(min(wait_s + 0.5, self.post_s + 1.0))
            recorder, assembler, aligner = self._routes[camera_id]
            clock = aligner.snapshot() if aligner is not None else {}
            result = assembler.assemble(event_id, trigger_ts, clock, tag)
            if not result.get("ok"):
                self._done(done_cb, (
                    event_id, tag, "", "", 0.0, True,
                    _iso(trigger_ts - self.pre_s),
                    _iso(trigger_ts + self.post_s),
                    _public_uri(recorder.rtsp_uri), "missing",
                    result.get("reason", "raw_unavailable"), "", ""), "raw")
                continue
            path = result["path"]
            digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            if done_cb is not None:
                start, end = result["window"]
                actual_start, actual_end = result.get(
                    "actual", (start, end))
                self._done(done_cb, (
                    event_id, tag, path, digest, round(
                        actual_end - actual_start, 2),
                    result.get("status") == "truncated",
                    _iso(start), _iso(end), _public_uri(recorder.rtsp_uri),
                    result.get("status", "ready"), "",
                    _iso(actual_start), _iso(actual_end)), "raw")

    @staticmethod
    def _done(done_cb, args: tuple, variant: str) -> None:
        if done_cb is None:
            return
        try:
            done_cb(*args, variant=variant)
        except TypeError as exc:
            if "variant" not in str(exc):
                raise
            done_cb(*args)

    def close(self) -> None:
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=self.post_s + 5.0)
        for recorder, assembler, _ in self._routes.values():
            assembler.close()
            recorder.close()
        if self.fallback is not None:
            self.fallback.close()
