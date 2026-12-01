"""编排层：把帧源 → 检测 → 跟踪 → 规则 → 事件/信控/通知 串成闭环。

边界：只做组装与调度；各模块能力在各自包内。
运行形态：
- run(max_frames, speed)：顺序跑帧（speed=0 全速，供冒烟；speed=1 实时，供演示）；
- 多路源为逻辑并行：一轮各源各取一帧，共享同一份事件/信控/健康底座。
"""
from __future__ import annotations

import os
import threading
import time

from .api import ApiContext, ApiServer
from .api.preview import PreviewStore
from .config.models import SiteCfg, ZoneCfg
from .config.sources import normalize_rtsp_source, save_source_override
from .config.zones import normalize_zones, save_zone_override
from .domain import Frame, ObjClass, SignalRequest, iso_from_ts
from .events import ClipBuffer, ClipRecorder, EventManager, EventStore
from .ingestion.base import FrameSource
from .ingestion.synthetic import SyntheticSource
from .notify import Outbox
from .perception.detector import BlobDetector, Detector
from .perception.overlay import annotate_detections
from .perception.tracker import CentroidTracker
from .platform import AuditLog, Auth, HealthMonitor
from .rules.engine import RuleHit
from .rules.scenarios import build_rule
from .signal_link import SignalGate


def _build_source(cam_cfg, loop: bool) -> FrameSource:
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
    uri = os.environ.get("K3_RTSP_URL") or cam_cfg.uri
    return RtspSource(cam_cfg.camera_id, uri,
                      width=cam_cfg.width, height=cam_cfg.height, fps=cam_cfg.fps)


def build_detector(site: SiteCfg) -> Detector:
    """按配置构建检测器：默认合成演示，onnx 时加载板端量化模型。"""
    m = dict(site.models.get("detector", {}) or {})
    backend = str(m.get("backend", "blob")).lower()
    path = str(m.get("path", ""))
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


class EdgeApp:
    def __init__(self, site: SiteCfg, *, data_dir: str = "data",
                 config_path: str = "", loop: bool = False,
                 detector: Detector | None = None,
                 source_factory=None):
        self.site = site
        self.data_dir = data_dir
        self.config_path = config_path
        os.makedirs(data_dir, exist_ok=True)

        # 平台底座
        self.audit = AuditLog(os.path.join(data_dir, "audit.jsonl"))
        self.auth = Auth(site.tokens)
        self.health = HealthMonitor(data_dir)
        self.preview = PreviewStore(
            max_fps=float(os.environ.get("K3_PREVIEW_FPS", "10")))

        # 信控安全闸
        self.gate = SignalGate(site.signal, audit=self.audit)

        # 事件中心 + 通知
        self.store = EventStore(os.path.join(data_dir, "events.db"))
        self.outbox = Outbox(os.path.join(data_dir, "outbox"),
                             webhook_url=str(site.notify.get("webhook_url", "")),
                             timeout_s=float(site.notify.get("timeout_s", 2)),
                             audit=self.audit)
        self.clips = ClipBuffer()
        self.clip_recorder = ClipRecorder(self.clips,
                                          os.path.join(data_dir, "evidence"))
        self.manager = EventManager(self.store,
                                    os.path.join(data_dir, "evidence"),
                                    site.site_id, notify_cb=self._notify,
                                    audit=self.audit,
                                    clip_recorder=self.clip_recorder)

        # 感知与规则：一路摄像机一条流水线
        self.detector: Detector = detector or build_detector(site)
        self._det_stats: dict[str, dict] = {}
        self._rules_lock = threading.RLock()
        self._source_lock = threading.RLock()
        self._pipes = []
        self.loop = loop
        self._source_factory = source_factory or (
            lambda camera: _build_source(camera, loop))
        factory = self._source_factory
        for cam in site.cameras:
            rules = [(sc, build_rule(sc)) for sc in site.scenarios
                     if sc.camera_id == cam.camera_id]
            source = factory(cam)
            pipe = {
                "camera": cam,
                "source": source,
                "tracker": CentroidTracker(),
                "rules": rules,
            }
            if hasattr(source, "set_frame_sink"):
                source.set_frame_sink(
                    lambda data, width, height, cid=cam.camera_id:
                    self.preview.submit_raw(cid, data, width, height))
                pipe["live_preview"] = True
            self._pipes.append(pipe)

    # ---------------- 组装细节 ----------------

    def _notify(self, ev) -> None:
        self.outbox.post(ev)
        self.outbox.flush()

    def health_snapshot(self) -> dict:
        snapshot = self.health.snapshot(
            signal_info=self.gate.readback(),
            counts={"events_open": self.store.count_open(),
                    "outbox_pending": self.outbox.pending_count()},
        )
        for source in snapshot["sources"]:
            camera_id = source["camera_id"]
            source.update({
                "detections_last": 0,
                "person_count": 0,
                "vehicle_count": 0,
                "non_motor_count": 0,
                "inference_ms": 0.0,
                "detector_model": self.detector.model_version,
            })
            source.update(self._det_stats.get(camera_id, {}))
            source.update(self.preview.stats(camera_id))
        return snapshot

    def api_context(self, config_path: str = "") -> ApiContext:
        return ApiContext(site=self.site, store=self.store, manager=self.manager,
                          gate=self.gate, auth=self.auth, audit=self.audit,
                          health_snapshot=self.health_snapshot,
                          config_path=config_path,
                          preview_frame=self.preview.get,
                          preview_wait=self.preview.wait_next,
                          zones_get=self.zones_for_camera,
                          zones_put=self.update_zones,
                          sources_get=self.sources_for_camera,
                          sources_put=self.update_source)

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
                "scenario": scenario.scenario if scenario else "",
                "source": camera.source,
                "uri": camera.uri,
                "width": camera.width,
                "height": camera.height,
                "fps": camera.fps,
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
        clean = normalize_rtsp_source(raw_source)
        if not self.config_path:
            raise ValueError("config_path_not_available")
        save_source_override(
            self.config_path, self.site.site_id, camera_id,
            clean, scenario_name)
        camera.source = clean["source"]
        camera.uri = clean["uri"]
        camera.width = clean["width"]
        camera.height = clean["height"]
        camera.fps = clean["fps"]

        pipe = next(
            (item for item in self._pipes
             if item["camera"].camera_id == camera_id), None)
        if pipe is not None:
            new_source = self._source_factory(camera)
            new_source.open()
            old_source = pipe["source"]
            with self._source_lock:
                pipe["source"] = new_source
                pipe["tracker"] = CentroidTracker()
                pipe.pop("_last_state", None)
                if hasattr(new_source, "set_frame_sink"):
                    new_source.set_frame_sink(
                        lambda data, width, height, cid=camera_id:
                        self.preview.submit_raw(cid, data, width, height))
                    pipe["live_preview"] = True
                else:
                    pipe.pop("live_preview", None)
            try:
                old_source.close()
            except Exception:
                pass
            self.health.update_source(new_source.status())
        return self.sources_for_camera(camera_id)

    # ---------------- 帧处理 ----------------

    def _handle_hit(self, pipe, sc, rule, hit: RuleHit, frame: Frame) -> None:
        if hit.kind.startswith("event_"):
            self.manager.on_hit(
                hit, camera_id=pipe["camera"].camera_id, scenario=sc.scenario,
                rule_version=sc.rule_version,
                model_version=self.detector.model_version, frame=frame,
                fps=pipe["camera"].fps)
        elif hit.kind == "demand_on":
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
            self.gate.submit(req, hit.ts)
        elif hit.kind == "demand_off":
            p = hit.payload
            self.gate.cancel_by_approach(str(p["junction_id"]), str(p["approach_id"]))
        elif hit.kind == "occupancy":
            self.audit.log("rules", "occupancy", camera=pipe["camera"].camera_id,
                           scenario=sc.scenario, **hit.payload)

    def process_frame(self, pipe, frame: Frame, source=None) -> None:
        source = source or pipe["source"]
        st = source.status()
        if st.get("state") == "ok" and pipe.get("_last_state") == "reconnecting":
            pipe["tracker"] = CentroidTracker()
        pipe["_last_state"] = st.get("state")
        self.clips.push(pipe["camera"].camera_id, frame.ts, frame.image)
        started = time.perf_counter()
        dets = self.detector.detect(frame.image)
        inference_ms = (time.perf_counter() - started) * 1000.0
        person_count = sum(d.cls is ObjClass.PERSON for d in dets)
        vehicle_count = sum(d.cls is ObjClass.VEHICLE for d in dets)
        non_motor_count = sum(d.cls is ObjClass.NON_MOTOR for d in dets)
        camera_id = pipe["camera"].camera_id
        self._det_stats[camera_id] = {
            "detections_last": len(dets),
            "person_count": person_count,
            "vehicle_count": vehicle_count,
            "non_motor_count": non_motor_count,
            "inference_ms": round(inference_ms, 1),
            "detected_at": iso_from_ts(time.time()),
        }
        if not pipe.get("live_preview"):
            self.preview.submit_image(
                camera_id,
                annotate_detections(frame.image, dets, inference_ms))
        tracks = pipe["tracker"].update(frame.ts, dets)
        with self._rules_lock:
            rules = list(pipe["rules"])
        for sc, rule in rules:
            for hit in rule.update(frame.ts, tracks):
                self._handle_hit(pipe, sc, rule, hit, frame)
        self.gate.tick(frame.ts)
        self.health.update_source(st)

    def run(self, max_frames: int | None = None, speed: float = 0.0) -> dict:
        """跑帧。max_frames 指每路源的帧数上限；speed=0 全速，>0 按倍速实时。"""
        for pipe in self._pipes:
            pipe["source"].open()
        rounds = 0
        exhausted: set[int] = set()
        t_start = time.monotonic()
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
                self.process_frame(pipe, frame, source)
            rounds += 1
            if speed > 0:
                time.sleep(period / speed)
        stats = {"rounds": rounds,
                 "elapsed_s": round(time.monotonic() - t_start, 3),
                 "events": self.store.query(page_size=1)[1],
                 "signal_requests": len(self.gate.requests())}
        self.audit.log("app", "run_finished", **stats)
        return stats

    def close(self) -> None:
        for pipe in self._pipes:
            pipe["source"].close()
        self.preview.close()
        self.clip_recorder.close()
        self.clips.clear()
        self.store.close()
