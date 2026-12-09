"""Asynchronous, side-effect-isolated rule replay jobs."""
from __future__ import annotations

import copy
import json
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .config.loader import load_site
from .config.sources import VIDEO_EXTENSIONS
from .config.versions import version_dir


def _iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(
        timespec="seconds")


class ReplayJobs:
    """Run one replay at a time against an isolated EdgeApp instance."""

    def __init__(self, config_path: str, max_jobs: int = 50):
        self.config_path = str(config_path or "")
        self.max_jobs = max(5, int(max_jobs))
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="rule-replay")

    def _config_path(self, ref: str) -> tuple[Path, bool]:
        current = Path(self.config_path)
        if not self.config_path or not current.is_file():
            raise ValueError("config_path_not_available")
        if ref in ("", "current"):
            return current, True
        if ref == "draft":
            draft = current.with_suffix(".draft.yaml")
            if not draft.is_file():
                raise ValueError("draft_not_found")
            return draft, True
        candidate = version_dir(self.config_path) / f"{ref}.yaml"
        if not candidate.is_file():
            raise ValueError(f"config_version_not_found: {ref}")
        return candidate, True

    @staticmethod
    def _request(raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("请求体必须是对象")
        camera_id = str(raw.get("camera_id", "")).strip()
        scenario = str(raw.get("scenario", "")).strip().upper()
        source = raw.get("source", {})
        if not camera_id:
            raise ValueError("camera_id 不能为空")
        if scenario not in ("F01", "F02", "F03"):
            raise ValueError("scenario 必须是 F01/F02/F03")
        if not isinstance(source, dict) or source.get("type") != "file":
            raise ValueError("source.type 必须为 file")
        path = Path(str(source.get("path", "") or "")).expanduser().resolve()
        if path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_file():
            raise ValueError("回放文件不存在或格式不支持")
        config_ref = str(raw.get("config_ref", "draft") or "draft").strip()
        max_frames = raw.get("max_frames", 0)
        if (isinstance(max_frames, bool) or not isinstance(max_frames, int)
                or max_frames < 0 or max_frames > 1_000_000):
            raise ValueError("max_frames 必须为 0-1000000 的整数")
        return {
            "camera_id": camera_id,
            "scenario": scenario,
            "source": {"type": "file", "path": str(path)},
            "config_ref": config_ref,
            "max_frames": max_frames,
        }

    def submit(self, raw: dict) -> dict:
        request = self._request(raw)
        self._config_path(request["config_ref"])
        job_id = uuid.uuid4().hex
        job = {
            "job_id": job_id,
            "status": "queued",
            "progress": 0.0,
            "created_at": _iso_now(),
            "started_at": "",
            "finished_at": "",
            "request": request,
            "result": None,
            "error": "",
        }
        with self._lock:
            while len(self._jobs) >= self.max_jobs:
                oldest = next(iter(self._jobs))
                if self._jobs[oldest]["status"] in ("queued", "running"):
                    break
                self._jobs.pop(oldest)
            self._jobs[job_id] = job
        self._executor.submit(self._run, job_id)
        return self.get(job_id)

    def get(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(str(job_id))
            if job is None:
                raise KeyError(f"replay_job_not_found: {job_id}")
            return json.loads(json.dumps(job, ensure_ascii=False, default=str))

    def _run(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job["status"] = "running"
            job["started_at"] = _iso_now()
        started = time.monotonic()
        try:
            result = self._execute(job["request"])
        except Exception as exc:
            with self._lock:
                job["status"] = "failed"
                job["error"] = f"{type(exc).__name__}: {exc}"
                job["finished_at"] = _iso_now()
            return
        result["elapsed_s"] = round(time.monotonic() - started, 3)
        with self._lock:
            job["status"] = "completed"
            job["progress"] = 1.0
            job["result"] = result
            job["finished_at"] = _iso_now()

    def _execute(self, request: dict) -> dict:
        config_path, apply_overrides = self._config_path(
            request["config_ref"])
        site = copy.deepcopy(load_site(
            str(config_path), apply_overrides=apply_overrides))
        camera = site.camera(request["camera_id"])
        if camera is None:
            raise ValueError(f"camera_not_found: {request['camera_id']}")
        scenarios = [
            item for item in site.scenarios
            if item.camera_id == camera.camera_id
            and item.scenario == request["scenario"]
        ]
        if not scenarios:
            raise ValueError(
                f"scenario_not_found: {request['scenario']}@{camera.camera_id}")

        camera.source = "file"
        camera.uri = request["source"]["path"]
        camera.scene = ""
        site.cameras = [camera]
        site.scenarios = scenarios
        site.signal = dict(site.signal)
        site.signal["mode"] = "off"
        site.notify = {"webhook_url": ""}
        site.evidence = dict(site.evidence)
        site.evidence["enabled"] = False
        site.models = copy.deepcopy(site.models)
        site.models.setdefault("vlm", {})["enabled"] = False

        timeline = []
        from .app import EdgeApp
        with tempfile.TemporaryDirectory(prefix="k3-replay-") as data_dir:
            app = EdgeApp(site, data_dir=data_dir, config_path="", loop=False)

            def observe(sc, hit, frame) -> None:
                timeline.append({
                    "time_s": round(float(frame.mono), 3),
                    "timestamp": float(frame.ts),
                    "scenario": sc.scenario,
                    "rule_version": sc.rule_version,
                    "kind": hit.kind,
                    "severity": hit.severity.value,
                    "matched": True,
                    "payload": dict(hit.payload),
                })

            app._hit_observer = observe
            try:
                stats = app.run(
                    max_frames=request["max_frames"] or None, speed=0.0)
                model_version = app.detector.model_version
            finally:
                app.close()
        return {
            "camera_id": camera.camera_id,
            "scenario": request["scenario"],
            "source": request["source"],
            "config_ref": request["config_ref"],
            "config_version": site.config_version,
            "model_version": model_version,
            "processed_frames": int(stats["rounds"]),
            "hit_count": len(timeline),
            "timeline": timeline,
            "isolated": True,
        }

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
