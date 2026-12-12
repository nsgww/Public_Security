"""编排层：把帧源 → 检测 → 跟踪 → 规则 → 事件/信控/通知 串成闭环。

边界：只做组装与调度；各模块能力在各自包内。
运行形态：
- run(max_frames, speed)：顺序跑帧（speed=0 全速，供冒烟；speed=1 实时，供演示）；
- 多路源为逻辑并行：一轮各源各取一帧，共享同一份事件/信控/健康底座。
"""
from __future__ import annotations

import math
import os
import io
from pathlib import Path
import threading
import time

import numpy as np

from .api import ApiContext, ApiServer
from .api.preview import PreviewStore
from .config.models import SiteCfg, ZoneCfg
from .config.cameras import CameraRegistry
from .config.credentials import (
    CredentialStore, credential_store_path, resolve_runtime_uri, resolve_uri,
    split_uri_credentials, stable_credential_ref)
from .config.model_overrides import (
    normalize_detector, normalize_pose, save_model_override, save_pose_override)
from .config.roles import (
    detector_role, role_model_file, role_runtime_path, resolve_model_file,
    service_roles)
from .config.rtsp_history import MAX_RTSP_HISTORY, RtspHistoryStore, rtsp_history_path
from .config.sources import normalize_source, save_source_override
from .config.thresholds import save_threshold_override
from .config.versions import load_for_hot_reload
from .config.zones import normalize_zones, save_zone_override
from .domain import (
    Frame, ObjClass, PoseObservation, Severity, SignalRequest, iso_from_ts)
from .events import (
    ClipBuffer, ClipRecorder, EventManager, EventStore, VlmReviewer,
    cleanup_evidence)
from .events.main_stream import DualStreamClipRecorder
from .events.privacy import protect_privacy
from .ingestion.base import FrameSource
from .ingestion.continuous import ContinuousVideoSource
from .ingestion.disconnected import DisconnectedSource
from .ingestion.quality import VideoQualityMonitor
from .ingestion.synthetic import SyntheticSource
from .ingestion.stream_clock import StreamClockAligner
from .notify import Outbox
from .onvif import OnvifClient, discover as discover_onvif
from .perception.detector import BlobDetector, Detector
from .perception.overlay import annotate_detections
from .perception.privacy_detector import SensitiveRegionDetector
from .perception.tracker import CentroidTracker
from .platform import AuditLog, Auth, HealthMonitor, TimeAuthority
from .rules.engine import RuleHit
from .rules.geometry import box_polygon_overlap_ratio
from .rules.scenarios import build_rule
from .replay import ReplayJobs
from .signal_link import SignalGate

_DETECTION_LABELS = {
    ObjClass.PERSON: "人员",
    ObjClass.VEHICLE: "车辆",
    ObjClass.NON_MOTOR: "非机动车",
}


def _build_tracker(camera, scenarios) -> CentroidTracker:
    f02 = next((scenario for scenario in scenarios
                if scenario.scenario == "F02"), None)
    if f02 is None:
        return CentroidTracker()
    grace_s = max(0.0, float(
        f02.params.get("occlusion_grace_s", 0.8)))
    max_coast = max(
        6, int(math.ceil(grace_s * max(1, int(camera.fps)))) + 1)
    return CentroidTracker(max_coast=max_coast)


class FreezeDetector:
    """低算力画面冻结检测：缩略灰度帧平均差持续低于阈值即判冻结。"""

    def __init__(self, diff_threshold: float = 0.25,
                 freeze_seconds: float = 10.0):
        self.diff_threshold = float(diff_threshold)
        self.freeze_seconds = float(freeze_seconds)
        self._last = None
        self._same_since = None
        self.frozen = False

    def update(self, image) -> bool:
        if image is None:
            return self.frozen
        sample = np.asarray(image)[::8, ::8]
        gray = sample[:, :, :3].astype(np.float32).mean(axis=2)
        now = time.monotonic()
        if self._last is not None and self._last.shape == gray.shape:
            diff = float(np.abs(gray - self._last).mean())
            if diff <= self.diff_threshold:
                self._same_since = self._same_since or now
                self.frozen = now - self._same_since >= self.freeze_seconds
            else:
                self._same_since = None
                self.frozen = False
        self._last = gray
        return self.frozen


def _build_source(cam_cfg, loop: bool,
                  credential_store: CredentialStore | None = None) -> FrameSource:
    if cam_cfg.source == "none":
        return DisconnectedSource(
            cam_cfg.camera_id, width=cam_cfg.width,
            height=cam_cfg.height, fps=cam_cfg.fps)
    if cam_cfg.source == "synthetic":
        return SyntheticSource(cam_cfg.camera_id, cam_cfg.scene,
                               width=cam_cfg.width, height=cam_cfg.height,
                               fps=cam_cfg.fps, loop=loop, t0=time.time())
    if cam_cfg.source == "file":
        from .ingestion.file_replay import FileReplaySource
        return FileReplaySource(cam_cfg.camera_id, cam_cfg.uri,
                                width=cam_cfg.width, height=cam_cfg.height,
                                fps=cam_cfg.fps, loop=loop)
    from .ingestion.rtsp import RtspSource
    inference = dict(cam_cfg.inference_stream or {})
    uri = str(inference.get("uri") or cam_cfg.uri)
    credential_ref = str(
        inference.get("credential_ref") or cam_cfg.credential_ref)
    if credential_store is not None:
        uri = resolve_uri(uri, credential_ref, credential_store)
    else:
        uri = resolve_runtime_uri(cam_cfg.camera_id, uri)
    uri = os.environ.get("K3_RTSP_URL") or uri
    return RtspSource(cam_cfg.camera_id, uri,
                      width=int(inference.get("width", cam_cfg.width)),
                      height=int(inference.get("height", cam_cfg.height)),
                      fps=float(inference.get("fps", cam_cfg.fps)))


def build_detector(site: SiteCfg) -> Detector:
    """按配置构建检测器：默认合成演示，onnx 时加载板端量化模型。"""
    m = dict(site.models.get("detector", {}) or {})
    backend = str(m.get("backend", "blob")).lower()
    role = detector_role(site)
    role_path = role_model_file(role)
    path = role_path or str(m.get("path", ""))
    if role_path:
        m["path"] = role_path
        m["role"] = role
        site.models["detector"] = m
    if backend in ("onnx", "auto") and path and os.path.exists(path):
        try:
            from .perception.onnx_yolo import OnnxYoloDetector
            return OnnxYoloDetector(
                path, input_size=int(m.get("input_size", 640)),
                conf=float(m.get("conf", 0.25)), iou=float(m.get("iou", 0.45)),
                threads=int(m.get("threads", 8)))
        except Exception:
            if backend == "onnx":
                raise
    return BlobDetector()


def build_pose_estimator(site: SiteCfg):
    config = dict(site.models.get("pose", {}) or {})
    path = str(config.get("path", "") or "")
    if not path or not os.path.isfile(path):
        return None
    from .perception.rtmpose import RtmPoseEstimator
    return RtmPoseEstimator(
        path, threads=int(config.get("threads", 8)),
        crop_margin=float(config.get("crop_margin", 1.25)))


def _freeze_detector(site: SiteCfg, camera_id: str) -> FreezeDetector:
    scenario = next(
        (item for item in site.scenarios
         if item.camera_id == camera_id and item.scenario == "F01"),
        None)
    params = dict(scenario.params) if scenario else {}
    return FreezeDetector(
        diff_threshold=float(params.get("freeze_diff_threshold", 0.25)),
        freeze_seconds=float(params.get("freeze_seconds", 10.0)),
    )


class EdgeApp:
    def _build_clip_pipeline(
            self, site: SiteCfg,
            stream_clocks: dict[str, StreamClockAligner]
    ) -> tuple[ClipBuffer, DualStreamClipRecorder]:
        """按一份完整配置构建隔离的双份证据管线；失败时关闭新资源。"""
        clip_cfg = dict(getattr(site, "evidence", {}) or {})
        clip_pre = float(clip_cfg.get("pre_s", 10.0))
        clip_post = float(clip_cfg.get("post_s", 20.0))
        clip_enabled = bool(clip_cfg.get("enabled", True))
        max_fps = max((camera.fps for camera in site.cameras), default=10)
        clips = ClipBuffer(
            window_s=clip_pre + clip_post + 2.0,
            max_frames=int((clip_pre + clip_post + 2.0) * max_fps) + 8)
        fallback = ClipRecorder(
            clips, os.path.join(self.data_dir, "evidence"),
            pre_s=clip_pre, post_s=clip_post,
            enabled=clip_enabled)
        recorder = DualStreamClipRecorder(
            os.path.join(self.data_dir, "evidence"),
            fallback=fallback, pre_s=clip_pre, post_s=clip_post,
            privacy_evidence=True)
        recorder.enabled = clip_enabled
        recorder.disabled_reason = (
            "" if clip_enabled else "disabled_by_config")
        try:
            for camera in site.cameras:
                if not clip_enabled:
                    break
                record = dict(camera.record_stream or {})
                if camera.source != "rtsp" or not record.get("uri"):
                    continue
                record_uri = resolve_uri(
                    str(record["uri"]),
                    str(record.get("credential_ref")
                        or camera.credential_ref),
                    self.credentials)
                inference = dict(camera.inference_stream or {})
                inference_uri = resolve_uri(
                    str(inference.get("uri") or camera.uri),
                    str(inference.get("credential_ref")
                        or camera.credential_ref),
                    self.credentials)
                if record_uri == inference_uri:
                    self.audit.log(
                        "video", "main_stream_recorder_skipped",
                        camera=camera.camera_id,
                        reason="same_as_inference")
                    continue
                status = recorder.add_camera(
                    camera.camera_id, record_uri,
                    os.path.join(self.data_dir, "recordings"),
                    stream_clocks[camera.camera_id],
                    segment_s=float(clip_cfg.get("segment_s", 2.0)))
                self.audit.log(
                    "video", "main_stream_recorder_start",
                    camera=camera.camera_id, ok=bool(status.get("ok")),
                    reason=status.get("reason", ""))
            return clips, recorder
        except Exception:
            recorder.close()
            clips.clear()
            raise

    def __init__(self, site: SiteCfg, *, data_dir: str = "data",
                 config_path: str = "", loop: bool = False,
                 detector: Detector | None = None,
                 source_factory=None, time_authority=None):
        self.site = site
        self.data_dir = data_dir
        evidence_cfg = dict(getattr(site, "evidence", {}) or {})
        self.retention_days = float(evidence_cfg.get("retention_days", 30.0))
        self._last_evidence_cleanup = time.monotonic()
        self.config_path = config_path
        self.replays = ReplayJobs(config_path)
        os.makedirs(data_dir, exist_ok=True)
        credential_path = (
            credential_store_path(config_path)
            if config_path else Path(data_dir) / "credentials.json")
        self.credentials = CredentialStore(credential_path)
        self.camera_registry = CameraRegistry(
            Path(config_path).with_suffix(".cameras.json")
            if config_path else Path(data_dir) / "cameras.json")
        self.rtsp_history = RtspHistoryStore(
            rtsp_history_path(config_path)
            if config_path else Path(data_dir) / "rtsp_history.json",
            site_id=site.site_id)
        for camera in site.cameras:
            if camera.source == "rtsp" and camera.uri:
                self.rtsp_history.record(
                    camera.uri, source="manual", camera_id=camera.camera_id)

        # 平台底座
        self.audit = AuditLog(os.path.join(data_dir, "audit.jsonl"))
        self.auth = Auth(site.tokens)
        self.time_authority = time_authority or TimeAuthority(audit=self.audit)
        self.time_authority.start()
        self.health = HealthMonitor(
            data_dir, time_authority=self.time_authority)
        preview_fps = float(os.environ.get("K3_PREVIEW_FPS", "12"))
        preview_max_width = int(os.environ.get(
            "K3_PREVIEW_MAX_WIDTH", "0"))
        preview_max_height = int(os.environ.get(
            "K3_PREVIEW_MAX_HEIGHT", "480"))
        preview_quality = int(os.environ.get(
            "K3_PREVIEW_JPEG_QUALITY", "72"))
        continuous_enabled = str(os.environ.get(
            "K3_CONTINUOUS_PREVIEW", "1")).lower() not in (
                "0", "false", "no", "off")
        continuous_fps = float(os.environ.get(
            "K3_CONTINUOUS_PREVIEW_FPS", "15"))
        continuous_max_width = int(os.environ.get(
            "K3_CONTINUOUS_PREVIEW_MAX_WIDTH", "0"))
        continuous_max_height = int(os.environ.get(
            "K3_CONTINUOUS_PREVIEW_MAX_HEIGHT", "1080"))
        continuous_quality = int(os.environ.get(
            "K3_CONTINUOUS_PREVIEW_JPEG_QUALITY", "75"))
        continuous_allow_same = str(os.environ.get(
            "K3_CONTINUOUS_PREVIEW_ALLOW_SAME_STREAM", "0")).lower() in (
                "1", "true", "yes", "on")
        self.preview = PreviewStore(
            max_fps=preview_fps, max_width=preview_max_width,
            max_height=preview_max_height, jpeg_quality=preview_quality)
        self.overlay_preview = PreviewStore(
            max_fps=continuous_fps, max_width=continuous_max_width,
            max_height=continuous_max_height,
            jpeg_quality=continuous_quality)
        self._continuous_enabled = continuous_enabled
        self._continuous_fps = continuous_fps
        self._continuous_max_width = continuous_max_width
        self._continuous_max_height = continuous_max_height
        self._continuous_allow_same_stream = continuous_allow_same
        self._continuous_sources: dict[str, ContinuousVideoSource] = {}
        self._continuous_lock = threading.RLock()
        self._overlay_state: dict[str, tuple] = {}
        self._overlay_clients: dict[str, int] = {}
        self._overlay_lock = threading.RLock()

        # 信控安全闸
        self.gate = SignalGate(
            site.signal, audit=self.audit,
            time_guard=self.time_authority.control_allowed)
        self.gate.start()

        # 事件中心 + 通知
        self.store = EventStore(
            os.path.join(data_dir, "events.db"), audit=self.audit)
        self.outbox = Outbox(os.path.join(data_dir, "outbox"),
                             webhook_url=str(site.notify.get("webhook_url", "")),
                             timeout_s=float(site.notify.get("timeout_s", 2)),
                             audit=self.audit)
        clip_cfg = dict(getattr(site, "evidence", {}) or {})
        self.stream_clocks: dict[str, StreamClockAligner] = {}
        self.quality_monitors: dict[str, VideoQualityMonitor] = {}
        for camera in site.cameras:
            self.stream_clocks[camera.camera_id] = StreamClockAligner(
                limit_ms=float(clip_cfg.get("stream_offset_limit_ms", 500.0)))
            self.quality_monitors[camera.camera_id] = VideoQualityMonitor(
                enter_frames=int(clip_cfg.get("quality_enter_frames", 3)),
                exit_frames=int(clip_cfg.get("quality_exit_frames", 3)))
        self.clips, self.clip_recorder = self._build_clip_pipeline(
            site, self.stream_clocks)
        vlm_cfg = dict(getattr(site, "models", {}).get("vlm", {}) or {})
        self.vlm = VlmReviewer(
            self.store, os.path.join(data_dir, "evidence"),
            gguf=str(vlm_cfg.get("gguf", "")),
            mmproj=str(vlm_cfg.get("mmproj", "")),
            timeout_s=float(vlm_cfg.get("timeout_s", 120.0)),
            max_tokens=int(vlm_cfg.get("max_tokens", 64)),
            enabled=bool(vlm_cfg.get("enabled", False)))
        self.manager = EventManager(self.store,
                                    os.path.join(data_dir, "evidence"),
                                    site.site_id, notify_cb=self._notify,
                                    audit=self.audit,
                                    clip_recorder=self.clip_recorder,
                                    vlm_reviewer=self.vlm,
                                    time_info_cb=self.time_authority.snapshot)
        self.outbox.reconcile_events(self.store.all_events())
        self.outbox.start_retry(
            interval_s=float(site.notify.get("retry_interval_s", 5.0)))

        # 感知与规则：一路摄像机一条流水线
        self.detector: Detector = detector or build_detector(site)
        self.privacy_detector = SensitiveRegionDetector()
        if "cv-pose" in service_roles(site):
            pose_file = role_model_file("cv-pose")
            if pose_file:
                pose_cfg = self.site.models.setdefault("pose", {})
                pose_cfg["path"] = pose_file
                pose_cfg["role"] = "cv-pose"
                pose_cfg["runtime_path"] = role_runtime_path("cv-pose")
        self.pose_estimator = None
        self._pose_load_error = ""
        try:
            self.pose_estimator = build_pose_estimator(site)
        except Exception as exc:
            self._pose_load_error = f"{type(exc).__name__}: {exc}"
            self.audit.log(
                "models", "pose_model_load_failed",
                error=self._pose_load_error)
        self._det_stats: dict[str, dict] = {}
        self._process_error_audit: dict[str, float] = {}
        self._latest_detections: dict[str, dict] = {}
        self._rules_lock = threading.RLock()
        self._source_lock = threading.RLock()
        self._model_lock = threading.RLock()
        self._detection_lock = threading.RLock()
        self._pipes = []
        self.loop = loop
        self._source_factory = source_factory or (
            lambda camera: _build_source(
                camera, loop, credential_store=self.credentials))
        factory = self._source_factory
        for cam in site.cameras:
            camera_scenarios = [
                sc for sc in site.scenarios if sc.camera_id == cam.camera_id]
            rules = [(sc, build_rule(sc)) for sc in camera_scenarios]
            source = factory(cam)
            pipe = {
                "camera": cam,
                "source": source,
                "tracker": _build_tracker(cam, camera_scenarios),
                "rules": rules,
                "freeze_detector": _freeze_detector(site, cam.camera_id),
                "quality_monitor": self.quality_monitors[cam.camera_id],
                "stream_clock": self.stream_clocks[cam.camera_id],
                "_pose_cache": {},
                "_pose_last_sample": {},
                "_pose_sample_count": {},
            }
            self._bind_source_preview(pipe)
            self._pipes.append(pipe)
            self._restart_continuous_preview(cam)

    # ---------------- 组装细节 ----------------

    def _notify(self, ev) -> None:
        self.outbox.post(ev)
        self.outbox.flush()

    def health_snapshot(self) -> dict:
        for pipe in self._pipes:
            source = pipe["source"]
            status = source.status()
            age = status.get("frame_age_ms")
            if age is None:
                continue
            if float(age) <= 15000.0:
                continue
            camera_id = pipe["camera"].camera_id
            now = time.monotonic()
            last = self._process_error_audit.get(f"source:{camera_id}", 0.0)
            if now - last < 30.0:
                continue
            self._process_error_audit[f"source:{camera_id}"] = now
            self.audit.log(
                "video", "source_auto_reconnect", camera=camera_id,
                frame_age_ms=age)
            try:
                with self._source_lock:
                    source.close()
                    source.open()
                self._reset_camera_runtime(camera_id)
            except Exception as exc:
                self.audit.log(
                    "video", "source_auto_reconnect_failed",
                    camera=camera_id, error=f"{type(exc).__name__}: {exc}")
        for pipe in self._pipes:
            self.health.update_source(pipe["source"].status())
        snapshot = self.health.snapshot(
            signal_info=self.gate.readback(),
            counts={"events_open": self.store.count_open(),
                    "outbox_pending": self.outbox.pending_count(),
                    "event_store_integrity": self.store.integrity_status["status"]},
            notification_info=self.outbox.snapshot(),
        )
        overlap_cameras: dict[str, set[str]] = {}
        for scenario in self.site.scenarios:
            if scenario.scenario != "F01":
                continue
            for zone in scenario.zones:
                group = str(zone.attrs.get("overlap_group", "") or "")
                if group:
                    overlap_cameras.setdefault(group, set()).add(
                        scenario.camera_id)
        pipe_by_camera = {
            pipe["camera"].camera_id: pipe for pipe in self._pipes
        }
        for source in snapshot["sources"]:
            camera_id = source["camera_id"]
            pipe = pipe_by_camera.get(camera_id, {})
            groups = [
                group for group, cameras in overlap_cameras.items()
                if camera_id in cameras and len(cameras) > 1
            ]
            source.update({
                "source_type": (
                    pipe["camera"].source if pipe else ""),
                "detections_last": 0,
                "person_count": 0,
                "vehicle_count": 0,
                "non_motor_count": 0,
                "excluded_last": 0,
                "inference_ms": 0.0,
                "inference_error": "",
                "detector_model": self.detector.model_version,
                "frozen": bool(pipe.get("_frozen", False)),
                "quality": pipe.get("_quality", {}),
                "stream_alignment": (
                    pipe["stream_clock"].snapshot()
                    if pipe.get("stream_clock") else {}),
                "record_stream": self.clip_recorder.status(camera_id),
                "overlap_groups": groups,
                "overlap_hint": "画面区域重叠，人数可能重复" if groups else "",
                "privacy_detection": self.privacy_detector.status(camera_id),
            })
            if source.get("source_type") == "none" or source.get("state") == "disconnected":
                source.update({
                    "detections_last": 0,
                    "person_count": 0,
                    "vehicle_count": 0,
                    "non_motor_count": 0,
                    "excluded_last": 0,
                    "inference_ms": 0.0,
                    "inference_error": "",
                    "detected_at": "",
                })
            else:
                source.update(self._det_stats.get(camera_id, {}))
            source.update(self.preview.stats(camera_id))
            source["overlay_preview"] = (
                self.overlay_preview.stats(camera_id))
            source["continuous_preview"] = (
                self._continuous_preview_status(camera_id))
        return snapshot

    def detections_for_camera(self, camera_id: str = "") -> dict:
        """返回最近一次归一化检测结果，供 WebUI 画布叠加显示。"""
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        if camera.source == "none":
            return {
                "camera_id": camera.camera_id,
                "width": camera.width,
                "height": camera.height,
                "detections": [],
                "age_ms": None,
                "stale": True,
                "model_version": self.detector.model_version,
            }
        with self._detection_lock:
            item = self._latest_detections.get(camera.camera_id)
            if item is None:
                return {
                    "camera_id": camera.camera_id,
                    "width": camera.width,
                    "height": camera.height,
                    "detections": [],
                    "age_ms": None,
                    "stale": True,
                    "model_version": self.detector.model_version,
                }
            age_ms = round(
                max(0.0, (time.monotonic() - item["_monotonic"]) * 1000.0), 1)
            stale = age_ms > 2500.0
            detections = (
                [] if stale else
                [dict(det) for det in item["detections"]])
            return {
                "camera_id": item["camera_id"],
                "width": item["width"],
                "height": item["height"],
                "source_ts": item["source_ts"],
                "inference_ms": item["inference_ms"],
                "model_version": item["model_version"],
                "detections": detections,
                "excluded_count": item.get("excluded_count", 0),
                "age_ms": age_ms,
                "stale": stale,
            }

    def _reset_camera_runtime(self, camera_id: str) -> None:
        self.preview.clear(camera_id)
        self.overlay_preview.clear(camera_id)
        with self._detection_lock:
            self._latest_detections.pop(camera_id, None)
            self._overlay_state.pop(camera_id, None)
        self._det_stats[camera_id] = {
            "detections_last": 0,
            "person_count": 0,
            "vehicle_count": 0,
            "non_motor_count": 0,
            "excluded_last": 0,
            "inference_ms": 0.0,
            "inference_error": "",
            "detected_at": "",
        }

    def _continuous_spec(self, camera) -> dict | None:
        if not self._continuous_enabled or camera.source == "none":
            return None
        if camera.source == "file":
            return None
        if camera.source != "rtsp":
            return None
        stream = dict(camera.record_stream or {})
        if not stream.get("uri"):
            stream = dict(camera.inference_stream or {})
        uri = str(stream.get("uri") or camera.uri)
        if not uri:
            return None
        ref = str(stream.get("credential_ref") or camera.credential_ref)
        stream_uri = resolve_uri(uri, ref, self.credentials)
        inference = dict(camera.inference_stream or {})
        inference_uri = str(inference.get("uri") or camera.uri)
        if inference_uri:
            inference_ref = str(
                inference.get("credential_ref") or camera.credential_ref)
            resolved_inference = resolve_uri(
                inference_uri, inference_ref, self.credentials)
            if (stream_uri == resolved_inference
                    and not self._continuous_allow_same_stream):
                return None
        return {
            "uri": stream_uri,
            "width": int(stream.get("width", camera.width) or camera.width),
            "height": int(
                stream.get("height", camera.height) or camera.height),
            "loop": False,
        }

    def _restart_continuous_preview(self, camera) -> None:
        camera_id = camera.camera_id
        with self._continuous_lock:
            old = self._continuous_sources.pop(camera_id, None)
            if old is not None:
                old.stop()
            spec = self._continuous_spec(camera)
            if spec is None:
                return
            source = ContinuousVideoSource(
                camera_id, str(spec["uri"]), fps=self._continuous_fps,
                max_width=self._continuous_max_width,
                max_height=self._continuous_max_height,
                source_width=int(spec["width"]),
                source_height=int(spec["height"]),
                loop=bool(spec["loop"]))
            source.set_frame_sink(
                lambda image, cid=camera_id:
                self._submit_continuous_overlay(cid, image))
            self._continuous_sources[camera_id] = source
            source.start()
            self.audit.log(
                "video", "continuous_preview_start", camera=camera_id,
                fps=self._continuous_fps,
                width=source.width or int(spec["width"]),
                height=source.height or int(spec["height"]))

    def _stop_all_continuous_previews(self) -> None:
        with self._continuous_lock:
            sources = list(self._continuous_sources.values())
            self._continuous_sources.clear()
        for source in sources:
            try:
                source.stop()
            except Exception:
                pass

    def _continuous_preview_status(self, camera_id: str) -> dict:
        with self._continuous_lock:
            source = self._continuous_sources.get(camera_id)
        if source is None:
            return {
                "enabled": bool(self._continuous_enabled),
                "state": "disabled" if not self._continuous_enabled
                else "not_configured",
            }
        return source.status()

    def _continuous_preview_ready(self, camera_id: str) -> bool:
        status = self._continuous_preview_status(camera_id)
        return (
            status.get("state") == "ok" and
            float(status.get("fps") or 0.0) >= 1.0
        )

    def _bind_source_preview(self, pipe: dict) -> None:
        source = pipe["source"]
        if not hasattr(source, "set_frame_sink"):
            pipe.pop("live_preview", None)
            return
        camera_id = pipe["camera"].camera_id
        source.set_frame_sink(
            lambda data, width, height, cid=camera_id:
            self._submit_source_preview(cid, data, width, height))
        pipe["live_preview"] = True

    def _submit_source_preview(
            self, camera_id: str, data: bytes, width: int, height: int) -> None:
        now = time.monotonic()
        with self._detection_lock:
            state = self._overlay_state.get(camera_id)
            if state is None:
                return
            sampled_at, label_items, privacy_items, inference_ms = state
            age_s = max(0.0, now - sampled_at)
            if age_s > 5.0:
                return
            labels = list(label_items) if age_s <= 2.5 else []
            privacy = list(label_items) + list(privacy_items)
        image = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
        clean, _ = protect_privacy(image, privacy, policy="balanced")
        self.preview.submit_raw(camera_id, clean.tobytes(), width, height)
        if (self.preview_overlay_active(camera_id)
                and not self._continuous_preview_ready(camera_id)):
            annotated = annotate_detections(clean, labels, inference_ms)
            self.overlay_preview.submit_image(camera_id, annotated)

    def _submit_continuous_overlay(self, camera_id: str, image) -> None:
        if not self.preview_overlay_active(camera_id):
            return
        now = time.monotonic()
        with self._detection_lock:
            state = self._overlay_state.get(camera_id)
            if state is None:
                return
            sampled_at, label_items, privacy_items, inference_ms = state
            age_s = max(0.0, now - sampled_at)
            if age_s > 5.0:
                return
            labels = list(label_items) if age_s <= 2.5 else []
            privacy = list(label_items) + list(privacy_items)
        try:
            clear_frame = np.asarray(image)
            clear_frame, _ = protect_privacy(
                clear_frame, privacy, policy="balanced")
            annotated = annotate_detections(
                clear_frame, labels, inference_ms)
            self.overlay_preview.submit_image(camera_id, annotated)
        except Exception:
            pass

    def _apply_f01_exclusions(
            self, camera_id: str, detections: list[Detection]
    ) -> tuple[list[Detection], int]:
        scenario = next(
            (item for item in self.site.scenarios
             if item.camera_id == camera_id and item.scenario == "F01"),
            None,
        )
        if scenario is None:
            return detections, 0
        excludes = [
            zone for zone in scenario.zones
            if zone.kind in ("polygon", "rect")
            and (zone.attrs.get("exclude", False)
                 or zone.attrs.get("category") == "exclude")
        ]
        if not excludes:
            return detections, 0
        default_ratio = float(
            scenario.params.get("exclude_overlap_ratio", 0.15))
        visible = []
        excluded_count = 0
        for detection in detections:
            is_excluded = (
                detection.cls is ObjClass.PERSON
                and any(
                    box_polygon_overlap_ratio(
                        (detection.x, detection.y,
                         detection.w, detection.h), zone.points)
                    >= float(zone.attrs.get(
                        "exclude_overlap_ratio", default_ratio))
                    for zone in excludes
                )
            )
            if is_excluded:
                excluded_count += 1
            else:
                visible.append(detection)
        return visible, excluded_count

    def acquire_preview_overlay(self, camera_id: str) -> dict:
        """登记一个检测框预览消费者；为 0 时不生成叠加帧。"""
        camera = self.site.camera(camera_id)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        with self._overlay_lock:
            count = self._overlay_clients.get(camera_id, 0) + 1
            self._overlay_clients[camera_id] = count
        return {"camera_id": camera_id, "clients": count}

    def release_preview_overlay(self, camera_id: str) -> dict:
        with self._overlay_lock:
            count = max(0, self._overlay_clients.get(camera_id, 0) - 1)
            if count:
                self._overlay_clients[camera_id] = count
            else:
                self._overlay_clients.pop(camera_id, None)
        return {"camera_id": camera_id, "clients": count}

    def preview_overlay_active(self, camera_id: str) -> bool:
        with self._overlay_lock:
            return self._overlay_clients.get(camera_id, 0) > 0

    def _available_models(self) -> list[dict]:
        roots = []
        if self.config_path:
            project_root = Path(self.config_path).resolve().parent.parent
            roots.append((str(project_root / "models"), True))
        configured = str(
            (self.site.models.get("detector", {}) or {}).get("path", ""))
        if configured and Path(configured).is_absolute():
            roots.append((str(Path(configured).parent), False))
        extra = os.environ.get("K3_MODEL_DIRS", "")
        roots.extend((item, True) for item in extra.split(os.pathsep) if item)
        found: list[dict] = []
        seen: set[str] = set()
        for root, recursive in roots:
            directory = Path(root)
            if not directory.is_dir():
                continue
            try:
                paths = sorted(
                    directory.rglob("*.onnx") if recursive
                    else directory.glob("*.onnx"))
            except OSError:
                continue
            for path in paths:
                resolved = str(path.resolve())
                if resolved in seen:
                    continue
                seen.add(resolved)
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                found.append({
                    "name": path.name,
                    "path": resolved,
                    "size": size,
                    "source": root,
                })
                if len(found) >= 200:
                    return found
        return found

    def models_for_camera(self, camera_id: str = "") -> dict:
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        configured = dict(self.site.models.get("detector", {}) or {})
        current = {
            "backend": configured.get("backend", "blob"),
            "path": configured.get("path", ""),
            "input_size": int(configured.get("input_size", 640)),
            "threads": int(configured.get("threads", 8)),
            "conf": float(configured.get("conf", 0.25)),
            "iou": float(configured.get("iou", 0.45)),
            "model_version": self.detector.model_version,
            "execution_provider": getattr(
                self.detector, "execution_provider", "CPU"),
        }
        return {
            "camera_id": camera.camera_id,
            "current": current,
            "available": self._available_models(),
        }

    def pose_model_for_camera(self, camera_id: str = "") -> dict:
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        configured = dict(self.site.models.get("pose", {}) or {})
        path = str(configured.get("path", ""))
        model_file = Path(path) if path else None
        exists = bool(model_file and model_file.is_file())
        size = model_file.stat().st_size if exists else 0
        return {
            "camera_id": camera.camera_id,
            "backend": configured.get("backend", "onnxruntime"),
            "path": path,
            "exists": exists,
            "size": size,
            "input_size": "192x256",
            "input_width": 192,
            "input_height": 256,
            "conf": float(configured.get("conf", 0.5)),
            "loaded": self.pose_estimator is not None,
            "model_version": (
                self.pose_estimator.model_version
                if self.pose_estimator is not None else ""),
            "execution_provider": (
                self.pose_estimator.execution_provider
                if self.pose_estimator is not None else ""),
            "load_error": self._pose_load_error,
        }

    def update_pose_model(self, camera_id: str, raw: dict) -> dict:
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        clean = normalize_pose(raw)
        model_path = Path(clean["path"])
        if not model_path.is_file():
            raise ValueError(f"姿势模型文件不存在: {model_path}")
        from .perception.rtmpose import RtmPoseEstimator
        new_estimator = RtmPoseEstimator(
            clean["path"], threads=clean["threads"],
            crop_margin=clean["crop_margin"])
        persist = raw.get("persist", True)
        if persist and self.config_path:
            save_pose_override(self.config_path, self.site.site_id, clean)
        with self._model_lock:
            self.site.models.setdefault("pose", {}).update(clean)
            self.pose_estimator = new_estimator
            self._pose_load_error = ""
        self.audit.log(
            "api", "pose_model_switch", camera_id=camera.camera_id,
            model_path=clean["path"], input_size="192x256",
            conf=clean["conf"], persisted=bool(persist and self.config_path))
        return self.pose_model_for_camera(camera.camera_id)

    def models_reload(self, raw: dict) -> dict:
        """OpenStore 热加载：按 role 用新 runtimePath 重建内存模型。"""
        if not isinstance(raw, dict):
            raise ValueError("reload 请求体必须是对象")
        role = str(raw.get("role", "") or "").strip()
        if not role:
            raise ValueError("role 不能为空")
        roles = service_roles(self.site)
        if role not in roles:
            raise ValueError(f"本服务不处理 role: {role}")
        runtime_path = str(raw.get("runtimePath", "") or "").strip()
        if not runtime_path:
            runtime_path = role_runtime_path(role)
        model_file = resolve_model_file(runtime_path)
        if not model_file:
            raise ValueError(
                f"role {role} 模型不可用: {runtime_path or 'current-roles.json 未配置'}")
        if role == "cv-counts" or role.startswith("cv-yolo"):
            configured = dict(self.site.models.get("detector", {}) or {})
            from .perception.onnx_yolo import OnnxYoloDetector
            new_detector = OnnxYoloDetector(
                model_file, input_size=int(configured.get("input_size", 640)),
                conf=float(configured.get("conf", 0.25)),
                iou=float(configured.get("iou", 0.45)),
                threads=int(configured.get("threads", 8)))
            with self._model_lock:
                self.detector = new_detector
                detector_cfg = self.site.models.setdefault("detector", {})
                detector_cfg["path"] = model_file
                detector_cfg["runtime_path"] = runtime_path
                detector_cfg["role"] = role
            self.audit.log(
                "api", "model_reload", role=role, runtime_path=runtime_path,
                model_path=model_file,
                model_version=new_detector.model_version)
        elif role == "cv-pose":
            configured = dict(self.site.models.get("pose", {}) or {})
            from .perception.rtmpose import RtmPoseEstimator
            new_pose = RtmPoseEstimator(
                model_file, threads=int(configured.get("threads", 8)),
                crop_margin=float(configured.get("crop_margin", 1.25)))
            with self._model_lock:
                pose_cfg = self.site.models.setdefault("pose", {})
                pose_cfg["path"] = model_file
                pose_cfg["runtime_path"] = runtime_path
                pose_cfg["role"] = role
                self.pose_estimator = new_pose
                self._pose_load_error = ""
            self.audit.log(
                "api", "pose_model_reload", role=role,
                runtime_path=runtime_path, model_path=model_file)
        elif role in ("cv-face", "cv-plate"):
            key = "face_model" if role == "cv-face" else "plate_model"
            privacy_cfg = self.site.models.setdefault("privacy", {})
            privacy_cfg[key] = model_file
            privacy_cfg[f"{role}_runtime_path"] = runtime_path
            kwargs = (
                {"face_model": model_file} if role == "cv-face"
                else {"plate_model": model_file})
            self.privacy_detector.reconfigure(**kwargs)
            self.audit.log(
                "api", "privacy_model_reload", role=role,
                runtime_path=runtime_path, model_path=model_file)
        configured = dict(self.site.models.get("detector", {}) or {})
        return {
            "roles": roles,
            "reloaded": {
                "role": role,
                "runtimePath": runtime_path,
                "modelPath": model_file,
            },
            "detector": {
                "path": configured.get("path", ""),
                "model_version": self.detector.model_version,
                "execution_provider": getattr(
                    self.detector, "execution_provider", "CPU"),
            },
        }

    def update_model(self, camera_id: str, raw: dict) -> dict:
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        clean = normalize_detector(raw)
        model_path = Path(clean["path"])
        if not model_path.is_file():
            raise ValueError(f"模型文件不存在: {model_path}")
        from .perception.onnx_yolo import OnnxYoloDetector
        new_detector = OnnxYoloDetector(
            clean["path"], input_size=clean["input_size"],
            conf=clean["conf"], iou=clean["iou"], threads=clean["threads"])
        persist = raw.get("persist", True)
        if persist and self.config_path:
            save_model_override(
                self.config_path, self.site.site_id, clean)
        with self._model_lock:
            self.detector = new_detector
            self.site.models.setdefault("detector", {}).update(clean)
        self.audit.log(
            "api", "model_switch", camera_id=camera.camera_id,
            model_path=clean["path"],
            model_version=new_detector.model_version,
            execution_provider=new_detector.execution_provider,
            persisted=bool(persist and self.config_path))
        return self.models_for_camera(camera.camera_id)

    def detect_image_bytes(self, data: bytes, filename: str = "") -> dict:
        """Run the active detector on an uploaded JPEG/PNG/BMP/WebP image."""
        if not data:
            raise ValueError("图片内容为空")
        image = None
        try:
            import cv2
            decoded = cv2.imdecode(
                np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
            if decoded is not None:
                image = cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)
        except ImportError:
            pass
        if image is None:
            try:
                from PIL import Image, ImageOps
                with Image.open(io.BytesIO(data)) as source:
                    image = np.asarray(
                        ImageOps.exif_transpose(source).convert("RGB"))
            except Exception as exc:
                raise ValueError("不支持的图片格式或图片已损坏") from exc
        height, width = image.shape[:2]
        if width <= 0 or height <= 0 or width * height > 50_000_000:
            raise ValueError("图片尺寸非法或超过 5000 万像素")
        started = time.perf_counter()
        with self._model_lock:
            detector = self.detector
            detections = detector.detect(image)
        inference_ms = (time.perf_counter() - started) * 1000.0
        rows = [
            {
                "class": det.cls.value,
                "label": _DETECTION_LABELS.get(det.cls, det.cls.value),
                "confidence": round(float(det.conf), 4),
                "box": [round(float(det.x), 6), round(float(det.y), 6),
                        round(float(det.w), 6), round(float(det.h), 6)],
            }
            for det in detections
        ]
        return {
            "filename": filename,
            "width": width,
            "height": height,
            "detections": rows,
            "count": len(rows),
            "person_count": sum(row["class"] == "person" for row in rows),
            "vehicle_count": sum(row["class"] == "vehicle" for row in rows),
            "non_motor_count": sum(
                row["class"] == "non_motor" for row in rows),
            "inference_ms": round(inference_ms, 1),
            "model_version": detector.model_version,
            "execution_provider": getattr(
                detector, "execution_provider", "CPU"),
        }

    def _f03_rule(self, camera_id: str = ""):
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        pipe = next(
            (item for item in self._pipes
             if item["camera"].camera_id == camera.camera_id), None)
        if pipe is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        with self._rules_lock:
            for scenario, rule in pipe["rules"]:
                if scenario.scenario == "F03":
                    return camera, scenario, rule
        raise KeyError(f"f03_not_enabled: {camera.camera_id}")

    def f03_status(self, camera_id: str = "") -> dict:
        camera, scenario, rule = self._f03_rule(camera_id)
        status = rule.snapshot(time.time())
        status.update({
            "scenario": "F03",
            "rule_version": scenario.rule_version,
            "signal": self.gate.readback(
                str(scenario.params.get("junction_id", "")) or None),
        })
        return status

    def f03_manual_crossing(self, camera_id: str, raw: dict) -> dict:
        camera, scenario, rule = self._f03_rule(camera_id)
        action = str(raw.get("action", "request")).lower()
        operator = str(raw.get("operator", "operator"))
        note = str(raw.get("note", ""))
        approach_id = str(scenario.params.get("approach_id", "ped"))
        junction_id = str(scenario.params.get("junction_id", "jct-school"))
        if action == "cancel":
            cancelled = self.gate.cancel_by_approach(
                junction_id, approach_id)
            rule.record_manual_request(operator, "cancel")
            self.audit.log(
                "api", "f03_manual_crossing_cancel",
                camera=camera.camera_id, operator=operator, note=note,
                cancelled=cancelled)
            return {
                "cancelled": cancelled,
                "status": rule.snapshot(time.time()),
            }
        if action != "request":
            raise ValueError("action 必须为 request 或 cancel")
        ttl_s = float(raw.get(
            "ttl_s", max(1.0, float(scenario.params.get(
                "ttl_ms", 15000)) / 1000.0)))
        if ttl_s <= 0:
            raise ValueError("ttl_s 必须大于 0")
        now = time.time()
        req = SignalRequest(
            request_id=SignalRequest.new_id(),
            junction_id=junction_id,
            approach_id=approach_id,
            type="ped_cross",
            observed_at=iso_from_ts(now),
            expires_at=iso_from_ts(now + ttl_s),
            ttl_ms=int(ttl_s * 1000),
            observed_ts=now,
            expires_ts=now + ttl_s,
            quality={
                "manual": True,
                "operator": operator,
                "note": note,
            },
            config_version=self.site.config_version,
        )
        receipt = self.gate.submit(req, now, now_mono=time.monotonic())
        rule.record_manual_request(operator, "request", req.request_id)
        self.audit.log(
            "api", "f03_manual_crossing_request",
            camera=camera.camera_id, operator=operator, note=note,
            request_id=req.request_id, receipt=receipt)
        return {
            "request_id": req.request_id,
            "request": self.gate.request_data(req.request_id),
            "receipt": receipt,
            "status": rule.snapshot(now),
        }

    def f03_takeover(self, camera_id: str, raw: dict) -> dict:
        camera, scenario, rule = self._f03_rule(camera_id)
        active = bool(raw.get("active", True))
        operator = str(raw.get("operator", "operator"))
        note = str(raw.get("note", ""))
        status = rule.set_manual_takeover(active, operator)
        if active:
            self.gate.cancel_by_approach(
                str(scenario.params.get("junction_id", "jct-school")),
                str(scenario.params.get("approach_id", "ped")))
        self.audit.log(
            "api", "f03_manual_takeover",
            camera=camera.camera_id, active=active,
            operator=operator, note=note)
        status["signal"] = self.gate.readback(
            str(scenario.params.get("junction_id", "")) or None)
        return status

    def set_signal_mode(self, mode: str, actor: str = "system",
                        reason: str = "") -> dict:
        mode = str(mode or "").strip()
        previous = self.gate.mode
        self.gate.set_mode(mode)
        self.site.signal["mode"] = mode
        self.audit.log(
            actor, "signal_authorization",
            previous_mode=previous, mode=mode, reason=reason)
        return {
            "previous_mode": previous,
            "mode": mode,
            "readback": self.gate.readback(),
        }

    def api_context(self, config_path: str = "") -> ApiContext:
        return ApiContext(site=self.site, store=self.store, manager=self.manager,
                          gate=self.gate, auth=self.auth, audit=self.audit,
                          health_snapshot=self.health_snapshot,
                          config_path=config_path,
                          preview_frame=self.preview.get,
                          preview_wait=self.preview.wait_next,
                          preview_overlay_frame=self.overlay_preview.get,
                          preview_overlay_wait=self.overlay_preview.wait_next,
                          preview_overlay_acquire=self.acquire_preview_overlay,
                          preview_overlay_release=self.release_preview_overlay,
                          detections_get=self.detections_for_camera,
                          zones_get=self.zones_for_camera,
                          zones_put=self.update_zones,
                          sources_get=self.sources_for_camera,
                          sources_put=self.update_source,
                          camera_assets_get=self.camera_assets,
                          camera_assets_put=self.update_camera_asset,
                          rtsp_history_get=self.rtsp_history_for_camera,
                          onvif_discover=self.onvif_discover,
                          onvif_probe=self.onvif_probe,
                          models_get=self.models_for_camera,
                          models_put=self.update_model,
                          models_reload=self.models_reload,
                          signal_mode_set=self.set_signal_mode,
                          pose_model_get=self.pose_model_for_camera,
                          pose_model_put=self.update_pose_model,
                          f03_status=self.f03_status,
                          f03_manual_crossing=self.f03_manual_crossing,
                          f03_takeover=self.f03_takeover,
                          replay_start=self.replays.submit,
                          replay_get=self.replays.get,
                          image_detect=self.detect_image_bytes,
                          notification_records_get=self.outbox.records_for_event,
                          f01_thresholds_get=self.f01_thresholds_for_camera,
                          f01_thresholds_put=self.update_f01_thresholds,
                          config_reload=self.reload_config if config_path else None)

    _F01_COUNT_FIELDS = (
        "warn_n", "esc_n", "rec_n",
        "queue_warn_n", "queue_esc_n", "queue_rec_n",
    )
    _F01_DURATION_FIELDS = (
        "warn_s", "esc_s", "rec_s",
        "queue_warn_s", "queue_esc_s", "queue_rec_s",
    )
    _F01_THRESHOLD_FIELDS = _F01_COUNT_FIELDS + _F01_DURATION_FIELDS

    @staticmethod
    def _effective_f01_thresholds(params: dict) -> dict:
        count_defaults = {"warn_n": 20, "esc_n": 30, "rec_n": 15}
        duration_defaults = {"warn_s": 10.0, "esc_s": 15.0, "rec_s": 20.0}
        result = {
            key: int(params.get(key, default))
            for key, default in count_defaults.items()
        }
        result.update({
            key: float(params.get(key, default))
            for key, default in duration_defaults.items()
        })
        for key in (*count_defaults, *duration_defaults):
            queue_key = f"queue_{key}"
            result[queue_key] = (
                int(params.get(queue_key, result[key]))
                if key in count_defaults
                else float(params.get(queue_key, result[key]))
            )
        return result

    def f01_thresholds_for_camera(self, camera_id: str = "") -> dict:
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        scenario = next(
            (item for item in self.site.scenarios
             if item.camera_id == camera.camera_id and item.scenario == "F01"),
            None)
        if scenario is None:
            raise KeyError(f"F01_not_enabled: {camera.camera_id}")
        thresholds = self._effective_f01_thresholds(scenario.params)
        zones = []
        for zone in scenario.zones:
            category = zone.attrs.get("category", "watch")
            if category not in ("watch", "queue"):
                continue
            prefix = "queue_" if category == "queue" else ""
            zones.append({
                "zone_id": zone.zone_id,
                "category": category,
                "thresholds": {
                    name: (
                        int(zone.attrs.get(
                            f"{prefix}{name}", thresholds[f"{prefix}{name}"]))
                        if name.endswith("_n") else
                        float(zone.attrs.get(
                            f"{prefix}{name}", thresholds[f"{prefix}{name}"]))
                    )
                    for name in (
                        "warn_n", "esc_n", "rec_n",
                        "warn_s", "esc_s", "rec_s",
                    )
                },
            })
        return {
            "camera_id": camera.camera_id,
            "scenario": "F01",
            "thresholds": thresholds,
            "zones": zones,
        }

    def update_f01_thresholds(self, camera_id: str, scenario_name: str,
                              raw: dict) -> dict:
        if scenario_name != "F01":
            raise KeyError(f"scenario_not_found: {scenario_name}")
        camera = self.site.camera(camera_id)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        scenario = next(
            (item for item in self.site.scenarios
             if item.camera_id == camera_id and item.scenario == "F01"),
            None)
        if scenario is None:
            raise KeyError(f"F01_not_enabled: {camera_id}")
        if not isinstance(raw, dict) or not raw:
            raise ValueError("请求体必须包含至少一个人数或持续时间字段")
        unknown = set(raw) - set(self._F01_THRESHOLD_FIELDS)
        if unknown:
            raise ValueError(f"不支持的阈值字段: {', '.join(sorted(unknown))}")
        updates = {}
        for key, value in raw.items():
            if key in self._F01_COUNT_FIELDS:
                if (isinstance(value, bool) or not isinstance(value, int)
                        or value < 0 or value > 10000):
                    raise ValueError(f"{key} 必须为 0 到 10000 的整数")
                updates[key] = value
            else:
                if (isinstance(value, bool)
                        or not isinstance(value, (int, float))
                        or value < 0 or value > 86400):
                    raise ValueError(f"{key} 必须为 0 到 86400 的秒数")
                updates[key] = float(value)
        candidate = dict(scenario.params)
        candidate.update(updates)
        thresholds = self._effective_f01_thresholds(candidate)
        for prefix in ("", "queue_"):
            warn_n = thresholds[f"{prefix}warn_n"]
            esc_n = thresholds[f"{prefix}esc_n"]
            rec_n = thresholds[f"{prefix}rec_n"]
            if warn_n < 1 or esc_n < 1 or rec_n > warn_n or warn_n > esc_n:
                raise ValueError(
                    f"{prefix or 'watch'} 阈值需满足 0≤恢复人数≤预警人数≤升级人数，"
                    "且预警/升级人数必须大于 0")
        if not self.config_path:
            raise ValueError("config_path_not_available")
        changed = {}
        for key, value in updates.items():
            old_value = scenario.params.get(key)
            if old_value is None:
                old_value = self._effective_f01_thresholds(
                    scenario.params)[key]
            if abs(float(old_value) - float(value)) > 1e-9:
                changed[key] = value
        if not changed:
            return self.f01_thresholds_for_camera(camera_id)
        categories = set()
        if any(not key.startswith("queue_") for key in changed):
            categories.add("watch")
        if any(key.startswith("queue_") for key in changed):
            categories.add("queue")
        save_threshold_override(
            self.config_path, self.site.site_id, camera_id, "F01", changed)
        scenario.params.update(changed)
        closed_events = self.manager.close_open_for_threshold_change(
            camera_id=camera_id, scenario="F01",
            categories=categories, by="api")
        with self._rules_lock:
            for pipe in self._pipes:
                if pipe["camera"].camera_id != camera_id:
                    continue
                for sc, rule in pipe["rules"]:
                    if sc is not scenario or sc.scenario != "F01":
                        continue
                    rule.params.update(changed)
                    for runtimes, prefix in (
                            (getattr(rule, "_watch_runtime", []), ""),
                            (getattr(rule, "_queue_runtime", []), "queue_")):
                        for runtime in runtimes:
                            core = runtime["core"]
                            zone = runtime["zone"]
                            core.warn_n = int(rule._value(
                                zone, prefix, "warn_n", 20))
                            core.warn_s = float(rule._value(
                                zone, prefix, "warn_s", 10))
                            core.esc_n = int(rule._value(
                                zone, prefix, "esc_n", 30))
                            core.esc_s = float(rule._value(
                                zone, prefix, "esc_s", 15))
                            core.rec_n = int(rule._value(
                                zone, prefix, "rec_n", 15))
                            core.rec_s = float(rule._value(
                                zone, prefix, "rec_s", 20))
                            core.reset_timing()
        self.audit.log(
            "api", "f01_thresholds_update", camera_id=camera_id,
            thresholds=thresholds,
            closed_event_ids=[ev.event_id for ev in closed_events])
        return self.f01_thresholds_for_camera(camera_id)

    def zones_for_camera(self, camera_id: str = "") -> dict:
        camera = self.site.camera(camera_id) if camera_id else (
            self.site.cameras[0] if self.site.cameras else None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        scenarios = []
        for scenario in self.site.scenarios:
            if scenario.camera_id != camera.camera_id:
                continue
            scenarios.append({
                "scenario": scenario.scenario,
                "rule_version": scenario.rule_version,
                "params": dict(scenario.params),
                "zones": [
                    {
                        "zone_id": zone.zone_id,
                        "kind": zone.kind,
                        "points": [list(point) for point in zone.points],
                        "attrs": dict(zone.attrs),
                    }
                    for zone in scenario.zones
                ],
            })
        return {
            "site_id": self.site.site_id,
            "config_version": self.site.config_version,
            "camera_id": camera.camera_id,
            "width": camera.width,
            "height": camera.height,
            "scenarios": scenarios,
        }

    def update_zones(self, camera_id: str, scenario_name: str,
                     raw_zones) -> dict:
        scenario = next(
            (item for item in self.site.scenarios
             if item.scenario == scenario_name
             and item.camera_id == camera_id), None)
        if scenario is None:
            raise KeyError(f"scenario_not_found: {scenario_name}")
        zones = normalize_zones(raw_zones)
        if not self.config_path:
            raise ValueError("config_path_not_available")
        save_zone_override(
            self.config_path, self.site.site_id, camera_id,
            scenario_name, zones)
        scenario.zones = [
            ZoneCfg(
                zone_id=item["zone_id"], kind=item["kind"],
                points=[list(point) for point in item["points"]],
                attrs=dict(item["attrs"]))
            for item in zones
        ]
        self.manager.close_open_for_threshold_change(
            camera_id=camera_id, scenario=scenario_name, by="zone_update")
        with self._rules_lock:
            for pipe in self._pipes:
                if pipe["camera"].camera_id != camera_id:
                    continue
                pipe["rules"] = [
                    (sc, build_rule(sc) if sc.scenario == scenario_name else rule)
                    for sc, rule in pipe["rules"]
                ]
        return self.zones_for_camera(camera_id)

    def sources_for_camera(self, camera_id: str = "") -> dict:
        cameras = ([self.site.camera(camera_id)] if camera_id
                   else list(self.site.cameras))
        if not cameras or any(camera is None for camera in cameras):
            raise KeyError(f"camera_not_found: {camera_id}")
        rows = []
        for camera in cameras:
            scenario = next(
                (item for item in self.site.scenarios
                 if item.camera_id == camera.camera_id), None)
            rows.append({
                "camera_id": camera.camera_id,
                "device_id": camera.device_id or camera.camera_id,
                "scenario": scenario.scenario if scenario else "",
                "source": camera.source,
                "uri": camera.uri,
                "width": camera.width,
                "height": camera.height,
                "fps": camera.fps,
                "credential": self.credentials.public(
                    camera.credential_ref),
                "inference_stream": dict(camera.inference_stream or {
                    "uri": camera.uri, "width": camera.width,
                    "height": camera.height, "fps": camera.fps}),
                "record_stream": dict(camera.record_stream or {}),
                "asset": (
                    self.camera_registry.get(camera.camera_id)
                    or dict(camera.asset or {})),
                "runtime": self.clip_recorder.status(camera.camera_id),
            })
        return {"site_id": self.site.site_id, "sources": rows}

    def update_source(self, camera_id: str, scenario_name: str,
                      raw_source) -> dict:
        camera = self.site.camera(camera_id)
        scenario = next(
            (item for item in self.site.scenarios
             if item.scenario == scenario_name
             and item.camera_id == camera_id), None)
        if camera is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        if scenario is None:
            raise KeyError(f"scenario_not_found: {scenario_name}")
        if not isinstance(raw_source, dict):
            raise ValueError("source 必须是对象")
        payload = dict(raw_source)
        username = str(payload.pop("username", ""))
        password = str(payload.pop("password", ""))
        _, uri_credential = split_uri_credentials(
            str(payload.get("uri") or ""))
        if uri_credential is None and isinstance(
                payload.get("inference_stream"), dict):
            _, uri_credential = split_uri_credentials(
                str(payload["inference_stream"].get("uri") or ""))
        if uri_credential is not None:
            if not username:
                username = uri_credential["username"]
            if not password and uri_credential["password"]:
                password = uri_credential["password"]
                preserve_password = False
            else:
                preserve_password = True
        else:
            preserve_password = True
        credential_ref = str(
            payload.get("credential_ref") or camera.credential_ref or
            stable_credential_ref(camera_id))
        if username:
            self.credentials.set(
                credential_ref, username, password,
                preserve_empty_password=preserve_password)
            payload["credential_ref"] = credential_ref
            for name in ("inference_stream", "record_stream"):
                if isinstance(payload.get(name), dict):
                    payload[name] = dict(payload[name])
                    payload[name].setdefault("credential_ref", credential_ref)
        clean = normalize_source(payload)
        if not self.config_path:
            raise ValueError("config_path_not_available")
        save_source_override(
            self.config_path, self.site.site_id, camera_id,
            clean, scenario_name)
        if clean["source"] == "rtsp":
            self.rtsp_history.record(
                clean["uri"], source="manual", camera_id=camera_id)
            record_uri = str((clean.get("record_stream") or {}).get("uri", ""))
            if record_uri and record_uri != clean["uri"]:
                self.rtsp_history.record(
                    record_uri, source="manual", camera_id=camera_id)
        camera.source = clean["source"]
        camera.uri = clean["uri"]
        camera.width = clean["width"]
        camera.height = clean["height"]
        camera.fps = clean["fps"]
        camera.device_id = str(clean.get("device_id", camera.device_id))
        camera.credential_ref = str(
            clean.get("credential_ref", camera.credential_ref))
        camera.inference_stream = dict(
            clean.get("inference_stream", {}) or {})
        camera.record_stream = dict(clean.get("record_stream", {}) or {})
        if clean.get("asset") is not None:
            camera.asset = dict(clean["asset"])
            self.camera_registry.set(camera_id, camera.asset)

        pipe = next(
            (item for item in self._pipes
             if item["camera"].camera_id == camera_id), None)
        if pipe is not None:
            with self._source_lock:
                gen = int(pipe.get("_source_gen", 0)) + 1
                pipe["_source_gen"] = gen
            new_source = self._source_factory(camera)
            if clean["source"] == "file":
                self._switch_source_async(pipe, camera, new_source, gen)
            else:
                new_source.open()
                self._swap_source(pipe, camera, new_source, gen)
        record = dict(camera.record_stream or {})
        if camera.source == "rtsp" and record.get("uri"):
            record_uri = resolve_uri(
                str(record["uri"]),
                str(record.get("credential_ref") or camera.credential_ref),
                self.credentials)
            inference = dict(camera.inference_stream or {})
            inference_uri = resolve_uri(
                str(inference.get("uri") or camera.uri),
                str(inference.get("credential_ref") or camera.credential_ref),
                self.credentials)
            if record_uri == inference_uri:
                self.clip_recorder.remove_camera(camera_id)
                self.audit.log(
                    "video", "main_stream_recorder_skipped",
                    camera=camera_id, reason="same_as_inference")
            else:
                self.clip_recorder.add_camera(
                    camera_id, record_uri,
                    os.path.join(self.data_dir, "recordings"),
                    self.stream_clocks[camera_id],
                    segment_s=float(
                        self.site.evidence.get("segment_s", 2.0)))
        else:
            self.clip_recorder.remove_camera(camera_id)
        return self.sources_for_camera(camera_id)

    def _swap_source(self, pipe: dict, camera, new_source,
                     gen: int | None = None) -> None:
        with self._source_lock:
            if gen is not None and pipe.get("_source_gen") != gen:
                try:
                    new_source.close()
                except Exception:
                    pass
                return
            old_source = pipe["source"]
            pipe["source"] = new_source
            pipe["tracker"] = _build_tracker(
                camera, [sc for sc, _ in pipe["rules"]])
            pipe.pop("_last_state", None)
            self._bind_source_preview(pipe)
        try:
            if old_source is not new_source:
                old_source.close()
        except Exception:
            pass
        self._reset_camera_runtime(camera.camera_id)
        self._restart_continuous_preview(camera)
        self.health.update_source(new_source.status())

    def _switch_source_async(self, pipe: dict, camera,
                             new_source, gen: int | None = None) -> None:
        camera_id = camera.camera_id
        with self._source_lock:
            previous = pipe.get("_pending_source")
            pipe["_pending_source"] = new_source
        if previous is not None and previous is not new_source:
            try:
                previous.close()
            except Exception:
                pass

        def _worker() -> None:
            try:
                new_source.open()
            except Exception as exc:
                self.audit.log(
                    "video", "source_open_failed",
                    camera=camera_id, error=str(exc))
                return
            with self._source_lock:
                if (pipe.get("_pending_source") is not new_source
                        or pipe["camera"].source != "file"
                        or (gen is not None
                            and pipe.get("_source_gen") != gen)):
                    new_source.close()
                    return
                pipe.pop("_pending_source", None)
            self._swap_source(pipe, camera, new_source, gen)

        threading.Thread(
            target=_worker, daemon=True,
            name=f"source-open-{camera_id}").start()

    def camera_assets(self, camera_id: str = "") -> dict:
        if camera_id:
            camera = self.site.camera(camera_id)
            if camera is None:
                raise KeyError(f"camera_not_found: {camera_id}")
            return {
                "camera_id": camera_id,
                "asset": self.camera_registry.get(camera_id)
                or dict(camera.asset or {}),
            }
        return {
            "items": [
                {"camera_id": camera.camera_id,
                 "asset": self.camera_registry.get(camera.camera_id)
                 or dict(camera.asset or {})}
                for camera in self.site.cameras
            ]
        }

    def update_camera_asset(self, camera_id: str, asset: dict) -> dict:
        if self.site.camera(camera_id) is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        self.camera_registry.set(camera_id, asset)
        self.audit.log("config", "camera_asset_updated", camera=camera_id)
        return self.camera_assets(camera_id)

    def onvif_discover(self, timeout_s: float = 2.0,
                       interface: str = "0.0.0.0") -> dict:
        timeout_s = min(5.0, max(0.2, float(timeout_s)))
        return {"items": discover_onvif(timeout_s, interface)}

    def onvif_probe(self, endpoint: str, username: str = "",
                    password: str = "") -> dict:
        client = OnvifClient(endpoint, username, password)
        client.get_capabilities()
        try:
            device = client.get_device_information()
        except RuntimeError:
            device = {}
        profiles = client.get_profiles()
        for profile in profiles:
            token = profile.get("token", "")
            profile["uri"] = client.get_stream_uri(token) if token else ""
            if profile["uri"]:
                self.rtsp_history.record(
                    profile["uri"], source="onvif",
                    label=str(profile.get("name", "") or token),
                    endpoint=endpoint)
        return {"device": device, "profiles": profiles}

    def rtsp_history_for_camera(self, camera_id: str = "") -> dict:
        if camera_id and self.site.camera(camera_id) is None:
            raise KeyError(f"camera_not_found: {camera_id}")
        if not camera_id and self.site.cameras:
            camera_id = self.site.cameras[0].camera_id
        return {
            "camera_id": camera_id,
            "limit": MAX_RTSP_HISTORY,
            "items": self.rtsp_history.list(),
        }

    def reload_config(self, actor: str = "system") -> dict:
        """发布或回滚后重建感知/规则/信控，保留事件库与审计底座。"""
        if not self.config_path:
            raise ValueError("config_path_not_available")
        old_site = self.site
        old_pipes = list(self._pipes)
        old_detector = self.detector
        old_gate = self.gate
        old_clips = self.clips
        old_clip_recorder = self.clip_recorder
        candidate = load_for_hot_reload(Path(self.config_path))
        if candidate.site_id != old_site.site_id:
            raise ValueError("site_id 不能修改")

        created = []
        new_clips = None
        new_clip_recorder = None
        try:
            for camera in candidate.cameras:
                source = self._source_factory(camera)
                source.open()
                created.append((camera, source))
            new_detector = build_detector(candidate)
            new_pose = build_pose_estimator(candidate)
            clip_cfg = dict(getattr(candidate, "evidence", {}) or {})
            new_stream_clocks = {
                camera.camera_id: StreamClockAligner(
                    limit_ms=float(
                        clip_cfg.get("stream_offset_limit_ms", 500.0)))
                for camera in candidate.cameras
            }
            new_quality_monitors = {
                camera.camera_id: VideoQualityMonitor(
                    enter_frames=int(
                        clip_cfg.get("quality_enter_frames", 3)),
                    exit_frames=int(
                        clip_cfg.get("quality_exit_frames", 3)))
                for camera in candidate.cameras
            }
            new_clips, new_clip_recorder = self._build_clip_pipeline(
                candidate, new_stream_clocks)
            new_pipes = []
            for camera, source in created:
                camera_scenarios = [
                    sc for sc in candidate.scenarios
                    if sc.camera_id == camera.camera_id]
                rules = [(sc, build_rule(sc)) for sc in camera_scenarios]
                new_pipes.append({
                    "camera": camera,
                    "source": source,
                    "tracker": _build_tracker(camera, camera_scenarios),
                    "rules": rules,
                    "freeze_detector": _freeze_detector(
                        candidate, camera.camera_id),
                    "quality_monitor": new_quality_monitors[camera.camera_id],
                    "stream_clock": new_stream_clocks[camera.camera_id],
                    "_pose_cache": {},
                    "_pose_last_sample": {},
                    "_pose_sample_count": {},
                })
        except Exception:
            if new_clip_recorder is not None:
                new_clip_recorder.close()
            if new_clips is not None:
                new_clips.clear()
            for _, source in created:
                try:
                    source.close()
                except Exception:
                    pass
            raise
        try:
            self._stop_all_continuous_previews()
            with self._source_lock:
                self.site = candidate
                self.gate.close()
                self.gate = SignalGate(
                    candidate.signal, audit=self.audit,
                    time_guard=self.time_authority.control_allowed)
                self.gate.start()
                self.auth = Auth(candidate.tokens)
                self.detector = new_detector
                self.pose_estimator = new_pose
                self._pose_load_error = ""
                self.manager.site_id = candidate.site_id
                self.stream_clocks = new_stream_clocks
                self.quality_monitors = new_quality_monitors
                self._pipes = new_pipes
                self.clips = new_clips
                self.clip_recorder = new_clip_recorder
                self.manager._clip_recorder = new_clip_recorder
        except Exception:
            new_clip_recorder.close()
            new_clips.clear()
            for _, source in created:
                try:
                    source.close()
                except Exception:
                    pass
            raise
        old_clip_recorder.close()
        old_clips.clear()
        for camera, source in created:
            self._restart_continuous_preview(camera)
            self.health.update_source(source.status())
        for old_pipe in old_pipes:
            try:
                old_pipe["source"].close()
            except Exception:
                pass
        self.audit.log(actor, "config_hot_reload",
                       config_path=self.config_path,
                       from_version=old_site.config_version,
                       to_version=candidate.config_version)
        return {
            "from_version": old_site.config_version,
            "to_version": candidate.config_version,
            "site_id": candidate.site_id,
            "cameras": len(candidate.cameras),
            "scenarios": len(candidate.scenarios),
        }

    # ---------------- 帧处理 ----------------

    def _handle_hit(self, pipe, sc, rule, hit: RuleHit, frame: Frame) -> None:
        if hit.kind.startswith("event_"):
            if sc.scenario == "F03" and hit.kind == "event_new":
                readback = self.gate.readback(
                    str(sc.params.get("junction_id", "")) or None)
                hit.payload["phase"] = readback.get("phase")
                hit.payload["phase_mode"] = readback.get("mode")
                hit.payload["phase_source_ts"] = readback.get("source_ts")
                hit.payload["phase_known"] = bool(readback.get("phase"))
                hit.payload["manual_takeover"] = bool(
                    getattr(rule, "_manual_takeover", False))
                if not hit.payload["phase_known"]:
                    reasons = list(hit.payload.get("review_reasons", []))
                    if "phase_unknown" not in reasons:
                        reasons.append("phase_unknown")
                    hit.payload["review_reasons"] = reasons
                    hit.payload["uncertain"] = True
            self.manager.on_hit(
                hit, camera_id=pipe["camera"].camera_id, scenario=sc.scenario,
                rule_version=sc.rule_version,
                model_version=self.detector.model_version, frame=frame,
                fps=pipe["camera"].fps,
                detections=pipe.get("_privacy_detections"),
                source_uri=str(getattr(pipe["camera"], "uri", "") or ""))
        elif hit.kind in ("demand_on", "demand_escalate"):
            p = hit.payload
            req = SignalRequest(
                request_id=SignalRequest.new_id(),
                junction_id=str(p["junction_id"]), approach_id=str(p["approach_id"]),
                type=str(p.get("req_type", "vehicle_present")),
                observed_at=iso_from_ts(hit.ts),
                expires_at=iso_from_ts(hit.ts + float(p.get("ttl_ms", 8000)) / 1000.0),
                ttl_ms=int(p.get("ttl_ms", 8000)),
                observed_ts=hit.ts,
                expires_ts=hit.ts + float(p.get("ttl_ms", 8000)) / 1000.0,
                quality=dict(p.get("quality", {})),
                config_version=self.site.config_version,
            )
            receipt = self.gate.submit(
                req, hit.ts, now_mono=time.monotonic())
            self.audit.log(
                "rules", "ped_cross_demand",
                camera=pipe["camera"].camera_id, scenario=sc.scenario,
                level=p.get("level", "normal"),
                request_id=req.request_id, receipt=receipt)
        elif hit.kind == "demand_off":
            p = hit.payload
            self.gate.cancel_by_approach(str(p["junction_id"]), str(p["approach_id"]))
            self.audit.log(
                "rules", "ped_cross_cancel",
                camera=pipe["camera"].camera_id, scenario=sc.scenario,
                reason=p.get("reason", ""))
        elif hit.kind == "warning_on":
            p = hit.payload
            req = SignalRequest(
                request_id=SignalRequest.new_id(),
                junction_id=str(p["junction_id"]),
                approach_id=str(p["approach_id"]),
                type=str(p.get("req_type", "school_warning")),
                observed_at=iso_from_ts(hit.ts),
                expires_at=iso_from_ts(
                    hit.ts + float(p.get("ttl_ms", 60000)) / 1000.0),
                ttl_ms=int(p.get("ttl_ms", 60000)),
                observed_ts=hit.ts,
                expires_ts=hit.ts + float(p.get("ttl_ms", 60000)) / 1000.0,
                quality={"periods": list(p.get("periods", []))},
                config_version=self.site.config_version,
            )
            receipt = self.gate.submit(
                req, hit.ts, now_mono=time.monotonic())
            self.audit.log(
                "rules", "school_warning_on",
                camera=pipe["camera"].camera_id, request_id=req.request_id,
                receipt=receipt, periods=p.get("periods", []))
        elif hit.kind == "warning_off":
            p = hit.payload
            self.gate.cancel_by_approach(
                str(p["junction_id"]), str(p["approach_id"]))
            self.audit.log(
                "rules", "school_warning_off",
                camera=pipe["camera"].camera_id,
                reason=p.get("reason", ""))
        elif hit.kind == "occupancy":
            self.audit.log("rules", "occupancy", camera=pipe["camera"].camera_id,
                           scenario=sc.scenario, **hit.payload)
        elif hit.kind == "pedestrian_state":
            self.audit.log("rules", "pedestrian_state",
                           camera=pipe["camera"].camera_id,
                           scenario=sc.scenario, **hit.payload)

    def _pose_observations(self, pipe, frame: Frame, tracks, rule) -> dict:
        config = dict(self.site.models.get("pose", {}) or {})
        cache = pipe["_pose_cache"]
        ttl_s = float(config.get("cache_ttl_s", 1.5))
        alive = {track.track_id for track in tracks}
        for track_id, observation in list(cache.items()):
            if track_id not in alive or frame.ts - observation.ts > ttl_s:
                cache.pop(track_id, None)
                pipe["_pose_last_sample"].pop(track_id, None)
                pipe["_pose_sample_count"].pop(track_id, None)

        estimator = self.pose_estimator
        if estimator is None:
            return dict(cache)
        interval = float(config.get("sample_interval_s", 0.4))
        max_samples = int(config.get("max_samples_per_track", 3))
        min_box_px = int(config.get("min_box_px", 64))
        candidates = rule.pose_candidates(tracks)
        candidate = next((
            track for track in candidates
            if frame.ts - pipe["_pose_last_sample"].get(
                track.track_id, float("-inf")) >= interval
            and pipe["_pose_sample_count"].get(track.track_id, 0) < max_samples
            and track.det.h * frame.height >= min_box_px
        ), None)
        if candidate is None:
            return dict(cache)

        started = time.perf_counter()
        try:
            result = estimator.estimate(frame.image, candidate.det)
            observation = PoseObservation(
                track_id=candidate.track_id,
                ts=frame.ts,
                keypoints=list(result.get("keypoints", [])),
                score=float(result.get("score", 0.0)),
                model_version=estimator.model_version,
                inference_ms=round(
                    (time.perf_counter() - started) * 1000.0, 2),
            )
            cache[candidate.track_id] = observation
        except Exception as exc:
            observation = PoseObservation(
                track_id=candidate.track_id, ts=frame.ts,
                keypoints=[], score=0.0,
                model_version=getattr(
                    estimator, "model_version", "rtmpose"),
                inference_ms=round(
                    (time.perf_counter() - started) * 1000.0, 2),
                error=f"{type(exc).__name__}: {exc}",
            )
            cache[candidate.track_id] = observation
            self.audit.log(
                "models", "pose_inference_failed",
                camera=pipe["camera"].camera_id,
                track_id=candidate.track_id, error=observation.error)
        pipe["_pose_last_sample"][candidate.track_id] = frame.ts
        pipe["_pose_sample_count"][candidate.track_id] = (
            pipe["_pose_sample_count"].get(candidate.track_id, 0) + 1)
        return dict(cache)

    def _device_unavailable_after(self, camera_id: str) -> float:
        scenario = next(
            (item for item in self.site.scenarios
             if item.camera_id == camera_id and item.scenario == "F01"), None)
        params = scenario.params if scenario else {}
        try:
            return max(0.0, float(params.get("device_unavailable_s", 5.0)))
        except (TypeError, ValueError):
            return 5.0

    def _set_device_anomaly(self, pipe: dict, anomaly: str, active: bool,
                            ts: float, source_state: str = "") -> None:
        camera_id = pipe["camera"].camera_id
        alerts = pipe.setdefault("_device_alerts", {})
        key = f"DEVICE:{camera_id}:{anomaly}"
        is_open = self.manager.has_open_key(key)
        was_active = bool(alerts.get(anomaly, False))
        if active and (was_active or is_open):
            alerts[anomaly] = True
            return
        if not active and not was_active and not is_open:
            alerts[anomaly] = False
            return
        if not active and not is_open:
            alerts[anomaly] = False
            return
        message = {
            "source_unavailable": "视频源不可用", "frozen": "画面冻结",
            "overexposed": "画面过曝", "underexposed": "画面欠曝",
            "blurred": "画面模糊", "covered": "镜头遮挡",
            "stream_misaligned": "主子码流时间偏差超限",
        }.get(anomaly, "设备异常")
        kind = "event_new" if active else "event_recover"
        severity = ((Severity.CRITICAL if anomaly == "frozen" else Severity.WARN)
                    if active else Severity.INFO)
        hit = RuleHit(kind, ts, severity, {
            "key": key, "zone_id": "设备状态",
            "reason": message if active else f"{message}已恢复",
            "device_anomaly": anomaly, "source_state": source_state,
        })
        event = self.manager.on_hit(
            hit, camera_id=camera_id, scenario="DEVICE",
            rule_version="device-health-v1",
            model_version=self.detector.model_version)
        if event is not None:
            alerts[anomaly] = active

    def _update_source_anomaly(self, pipe: dict, status: dict,
                               now_mono: float, ts: float) -> None:
        state = str(status.get("state", "unknown")).lower()
        source_type = pipe["camera"].source
        # source=none 表示操作员主动断开，不属于设备故障。
        if source_type == "none":
            pipe.pop("_source_unavailable_since", None)
            self._set_device_anomaly(
                pipe, "source_unavailable", False, ts, source_state=state)
            return
        if source_type in ("file", "synthetic") and state == "exhausted":
            pipe.pop("_source_unavailable_since", None)
            return
        if state == "ok":
            pipe.pop("_source_unavailable_since", None)
            self._set_device_anomaly(
                pipe, "source_unavailable", False, ts, source_state=state)
            return
        since = pipe.setdefault("_source_unavailable_since", now_mono)
        if now_mono - since >= self._device_unavailable_after(
                pipe["camera"].camera_id):
            self._set_device_anomaly(
                pipe, "source_unavailable", True, ts, source_state=state)

    def process_frame(self, pipe, frame: Frame, source=None) -> None:
        source = source or pipe["source"]
        st = source.status()
        if st.get("source") == "none" or st.get("state") == "disconnected":
            return
        camera_id = pipe["camera"].camera_id
        now_mono = time.monotonic()
        self._update_source_anomaly(pipe, st, now_mono, frame.ts)
        if st.get("state") == "ok" and pipe.get("_last_state") == "reconnecting":
            pipe["tracker"] = _build_tracker(
                pipe["camera"], [sc for sc, _ in pipe["rules"]])
        pipe["_last_state"] = st.get("state")
        aligner = pipe.get("stream_clock")
        if aligner is not None:
            pipe["_stream_alignment"] = aligner.update(
                "sub",
                frame.media_ts if frame.media_ts is not None
                else (frame.arrival_wall_ts or frame.ts),
                frame.arrival_mono if frame.arrival_mono is not None
                else now_mono)
            self._set_device_anomaly(
                pipe, "stream_misaligned",
                bool(pipe["_stream_alignment"].get("calibrated")) and
                not bool(pipe["_stream_alignment"].get("within_limit")),
                frame.ts, source_state="ok")
        quality_monitor = pipe.get("quality_monitor")
        quality = (
            quality_monitor.update(frame.image, frame.ts)
            if quality_monitor is not None else {})
        pipe["_quality"] = quality
        for issue in ("overexposed", "underexposed", "blurred", "covered"):
            self._set_device_anomaly(
                pipe, issue, bool(quality.get(issue, {}).get("state")),
                frame.ts, source_state="ok")
        started = time.perf_counter()
        dets = self.detector.detect(frame.image)
        privacy_kinds = set()
        if any(det.cls is ObjClass.PERSON for det in dets):
            privacy_kinds.add("face")
        if any(det.cls in (ObjClass.VEHICLE, ObjClass.NON_MOTOR)
               for det in dets):
            privacy_kinds.add("plate")
        if privacy_kinds:
            self.privacy_detector.submit(
                camera_id, frame.image, privacy_kinds)
        privacy_regions = self.privacy_detector.regions(camera_id)
        privacy_detections = list(dets) + privacy_regions
        privacy_frame, _ = protect_privacy(
            frame.image, privacy_detections, policy="balanced")
        self.clips.push(camera_id, frame.ts, privacy_frame)
        pipe["_privacy_detections"] = privacy_detections
        visible_dets, excluded_count = self._apply_f01_exclusions(
            camera_id, dets)
        pipe["_detections"] = visible_dets
        freeze_detector = pipe.get("freeze_detector")
        frozen = freeze_detector.update(frame.image) if freeze_detector else False
        if frozen != bool(pipe.get("_frozen")):
            self.audit.log(
                "video", "source_frozen" if frozen else "source_freeze_cleared",
                camera=pipe["camera"].camera_id)
        pipe["_frozen"] = frozen
        inference_ms = (time.perf_counter() - started) * 1000.0
        person_count = sum(d.cls is ObjClass.PERSON for d in visible_dets)
        vehicle_count = sum(d.cls is ObjClass.VEHICLE for d in visible_dets)
        non_motor_count = sum(d.cls is ObjClass.NON_MOTOR for d in visible_dets)
        self._det_stats[camera_id] = {
            "detections_last": len(visible_dets),
            "person_count": person_count,
            "vehicle_count": vehicle_count,
            "non_motor_count": non_motor_count,
            "excluded_last": excluded_count,
            "inference_ms": round(inference_ms, 1),
            "detected_at": iso_from_ts(time.time()),
        }
        with self._detection_lock:
            self._latest_detections[camera_id] = {
                "camera_id": camera_id,
                "width": int(frame.width),
                "height": int(frame.height),
                "source_ts": iso_from_ts(frame.ts),
                "inference_ms": round(inference_ms, 1),
                "model_version": self.detector.model_version,
                "excluded_count": excluded_count,
                "detections": [
                    {
                        "class": det.cls.value,
                        "label": _DETECTION_LABELS.get(det.cls, det.cls.value),
                        "confidence": round(float(det.conf), 4),
                        "box": [round(float(det.x), 6),
                                round(float(det.y), 6),
                                round(float(det.w), 6),
                                round(float(det.h), 6)],
                    }
                    for det in visible_dets
                ],
                "_monotonic": time.monotonic(),
            }
            self._overlay_state[camera_id] = (
                time.monotonic(), tuple(visible_dets),
                tuple(privacy_regions), inference_ms)
        annotated = annotate_detections(
            privacy_frame, visible_dets, inference_ms)
        if not pipe.get("live_preview"):
            if (self.preview_overlay_active(camera_id)
                    and not self._continuous_preview_ready(camera_id)):
                self.overlay_preview.submit_image(camera_id, annotated)
            self.preview.submit_image(camera_id, privacy_frame)
        include_coasting = any(
            scenario.scenario == "F02"
            for scenario, _ in pipe["rules"])
        tracks = pipe["tracker"].update(
            frame.ts, visible_dets, include_coasting=include_coasting)
        with self._rules_lock:
            rules = list(pipe["rules"])
        for sc, rule in rules:
            if sc.scenario == "F02" and hasattr(rule, "pose_candidates"):
                poses = self._pose_observations(
                    pipe, frame, tracks, rule)
                hits = rule.update(frame.ts, tracks, poses)
            else:
                hits = rule.update(frame.ts, tracks)
            if frozen and sc.scenario == "F01":
                hits = [hit for hit in hits if hit.kind == "event_recover"]
            for hit in hits:
                observer = getattr(self, "_hit_observer", None)
                if callable(observer):
                    observer(sc, hit, frame)
                self._handle_hit(pipe, sc, rule, hit, frame)
        self.gate.tick(
            frame.ts, now_mono=time.monotonic(), sim_time=frame.ts)
        self.health.update_source(st)

    def run(self, max_frames: int | None = None, speed: float = 0.0) -> dict:
        """跑帧。max_frames 指每路源的帧数上限；speed=0 全速，>0 按倍速实时。"""
        for pipe in self._pipes:
            pipe["source"].open()
        rounds = 0
        exhausted: set[int] = set()
        t_start = time.monotonic()
        self._cleanup_evidence_if_due()
        min_fps = min(p["camera"].fps for p in self._pipes)
        period = 1.0 / min_fps  # 一轮各源各一帧 ≈ 一个帧周期
        while True:
            if max_frames is not None and rounds >= max_frames:
                break
            if len(exhausted) == len(self._pipes):
                break
            for i, pipe in enumerate(self._pipes):
                if i in exhausted:
                    continue
                with self._source_lock:
                    source = pipe["source"]
                frame = source.read()
                if frame is None:
                    self.health.update_source(source.status())
                    if getattr(source, "can_retry", False):
                        time.sleep(0.2)
                        continue
                    exhausted.add(i)
                    continue
                try:
                    self.process_frame(pipe, frame, source)
                except Exception as exc:
                    camera_id = pipe["camera"].camera_id
                    message = f"{type(exc).__name__}: {exc}"
                    self.health.update_source(source.status())
                    self._det_stats.setdefault(camera_id, {}).update({
                        "inference_error": message,
                        "inference_error_at": iso_from_ts(time.time()),
                    })
                    now = time.monotonic()
                    last = self._process_error_audit.get(camera_id, 0.0)
                    if now - last >= 5.0:
                        self._process_error_audit[camera_id] = now
                        self.audit.log(
                            "app", "frame_process_error",
                            camera=camera_id, error=message)
                    time.sleep(0.05)
            rounds += 1
            self._cleanup_evidence_if_due()
            if speed > 0:
                time.sleep(period / speed)
        stats = {"rounds": rounds,
                 "elapsed_s": round(time.monotonic() - t_start, 3),
                 "events": self.store.query(page_size=1)[1],
                 "signal_requests": len(self.gate.requests())}
        self.audit.log("app", "run_finished", **stats)
        return stats

    def close(self) -> None:
        self._stop_all_continuous_previews()
        self.privacy_detector.close()
        self.replays.close()
        self.gate.close()
        self.time_authority.close()
        self.outbox.close()
        for pipe in self._pipes:
            pipe["source"].close()
        self.preview.close()
        self.overlay_preview.close()
        self.clip_recorder.close()
        self.vlm.close()
        self.clips.clear()
        self.store.close()

    def _cleanup_evidence_if_due(self, force: bool = False) -> dict:
        now = time.monotonic()
        if not force and now - self._last_evidence_cleanup < 3600.0:
            return {"removed": 0, "bytes": 0}
        self._last_evidence_cleanup = now
        result = cleanup_evidence(
            os.path.join(self.data_dir, "evidence"),
            self.store, self.retention_days, audit=self.audit)
        self.audit.log(
            "storage", "retention_check",
            retention_days=self.retention_days,
            removed=result["removed"], bytes_freed=result["bytes"])
        return result
