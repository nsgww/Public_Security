"""本地 Web API：REST + SSE，stdlib 实现（板上零额外依赖）。

路由见 docs/02-接口契约.md。统一响应包 {"ok": ...}。
所有受保护接口使用站点 tokens 配置映射到真实角色。
"""
from __future__ import annotations

import json
import hashlib
import mimetypes
import os
import queue
import select
import shutil
import socket
import threading
import tempfile
import time
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import quote, unquote
from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit

from ..config import approvals, imports
from ..config.sources import MAX_VIDEO_BYTES, safe_video_path
from ..config.templates import (
    apply_template, copy_scenario_config, list_templates, template_detail)
from ..config.versions import (
    config_transaction, get_current_payload, get_draft, list_versions, publish,
    restore_config_state, rollback, save_draft, snapshot_config_state)
from ..ingestion.file_proxy import start_playback_video
from ..ingestion.hw_decode import supports_file_hw_decode
from ..platform.auth import AuthError
from .runtime_guard import (
    BoundedThreadingHTTPServer, configured_guards, with_runtime_metrics)

_UI_PATH = Path(__file__).resolve().parent / "web" / "index.html"
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _config_ui_enabled() -> bool:
    return os.environ.get(
        "K3_CONFIG_UI_ENABLED", "1").lower() in ("1", "true", "yes", "on")


def _config_ui_disabled(handler) -> bool:
    if _config_ui_enabled():
        return False
    handler._err("E_NOT_FOUND", "route_not_found", 404)
    return True


def _video_upload_index(target: Path) -> Path:
    return target.parent / "index.json"


def _load_video_upload_index(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_video_upload_index(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

class ApiContext:
    """API 层对编排层的只读依赖集合（避免反向依赖 app）。"""

    def __init__(self, *, site, store, manager, gate, auth, audit,
                 health_snapshot, config_path: str = "", preview_frame=None,
                 preview_wait=None, detections_get=None,
                 preview_overlay_frame=None, preview_overlay_wait=None,
                 preview_overlay_acquire=None, preview_overlay_release=None,
                 zones_get=None, zones_put=None,
                 sources_get=None, sources_put=None, models_get=None,
                 models_put=None, pose_model_get=None, f03_status=None,
                 models_reload=None, signal_mode_set=None,
                 pose_model_put=None,
                 f03_manual_crossing=None, f03_takeover=None,
                 replay_start=None, replay_get=None,
                 image_detect=None,
                 config_reload=None, f01_thresholds_get=None,
                 f01_thresholds_put=None,
                 notification_records_get=None,
                 camera_assets_get=None, camera_assets_put=None,
                 rtsp_history_get=None,
                 onvif_discover=None, onvif_probe=None):
        self.site = site
        self.store = store
        self.manager = manager
        self.gate = gate
        self.auth = auth
        self.audit = audit
        self.health_snapshot = health_snapshot   # callable() -> dict
        self.config_path = config_path
        self.preview_frame = preview_frame       # callable(camera_id) -> BMP bytes
        self.preview_wait = preview_wait         # callable(camera_id, seq, timeout)
        self.detections_get = detections_get     # callable(camera_id) -> dict
        self.preview_overlay_frame = preview_overlay_frame
        self.preview_overlay_wait = preview_overlay_wait
        self.preview_overlay_acquire = preview_overlay_acquire
        self.preview_overlay_release = preview_overlay_release
        self.zones_get = zones_get
        self.zones_put = zones_put
        self.sources_get = sources_get
        self.sources_put = sources_put
        self.models_get = models_get
        self.models_put = models_put
        self.models_reload = models_reload
        self.signal_mode_set = signal_mode_set
        self.pose_model_get = pose_model_get
        self.pose_model_put = pose_model_put
        self.f03_status = f03_status
        self.f03_manual_crossing = f03_manual_crossing
        self.f03_takeover = f03_takeover
        self.replay_start = replay_start
        self.replay_get = replay_get
        self.image_detect = image_detect
        self.config_reload = config_reload
        self.f01_thresholds_get = f01_thresholds_get
        self.f01_thresholds_put = f01_thresholds_put
        self.notification_records_get = notification_records_get
        self.camera_assets_get = camera_assets_get
        self.camera_assets_put = camera_assets_put
        self.rtsp_history_get = rtsp_history_get
        self.onvif_discover = onvif_discover
        self.onvif_probe = onvif_probe


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    ctx: ApiContext = None  # 由 ApiServer 注入

    # ---------------- 基础 ----------------

    def log_message(self, fmt, *args):  # 静音访问日志
        pass

    def _send_json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _ok(self, data) -> None:
        self._send_json({"ok": True, "data": data})

    def _err(self, code: str, msg: str, status: int) -> None:
        self._send_json({"ok": False, "error": {"code": code, "msg": msg}}, status)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _token(self) -> str | None:
        token = self.headers.get("X-Token")
        if token:
            return token
        query = parse_qs(urlparse(self.path).query)
        return query.get("token", [None])[0]

    def _require_any_role(self) -> str | None:
        """任意有效角色；失败时已写响应，返回 None。"""
        try:
            return self.ctx.auth.require(self._token())
        except AuthError as e:
            self._auth_error(e)
            return None

    def _auth_error(self, exc: AuthError) -> None:
        forbidden = str(exc) == "forbidden"
        self._err("E_FORBIDDEN" if forbidden else "E_UNAUTHORIZED",
                  str(exc), 403 if forbidden else 401)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _evidence_path(self, item: dict) -> Path | None:
        raw_path = item.get("path")
        if not raw_path:
            return None
        try:
            root = Path(self.ctx.manager.evidence_dir).resolve()
            path = Path(raw_path).resolve()
            path.relative_to(root)
        except (OSError, ValueError):
            return None
        return path if path.is_file() else None

    def _disk_evidence(self, event_id: str) -> list[dict]:
        try:
            root = Path(self.ctx.manager.evidence_dir).resolve()
        except (OSError, TypeError):
            return []
        if not root.is_dir():
            return []
        found: list[dict] = []
        try:
            paths = sorted(root.glob(f"{event_id}.*"))
        except OSError:
            return []
        for path in paths:
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix in (".jpg", ".jpeg", ".png", ".bmp", ".ppm"):
                kind = "snapshot"
            elif suffix in (".mp4", ".mkv", ".avi", ".mov"):
                kind = "clip"
            else:
                continue
            stage = "new"
            tail = path.name[len(event_id) + 1:-len(suffix)]
            if tail:
                stage = tail
            parts = stage.rsplit(".", 1)
            variant = parts[1] if len(parts) == 2 and parts[1] in (
                "raw", "privacy") else "privacy"
            if variant != "privacy":
                stage = parts[0]
            elif len(parts) == 2 and parts[1] == "privacy":
                stage = parts[0]
            found.append({
                "stage": stage,
                "variant": variant,
                "kind": kind,
                "status": "ready",
                "path": str(path),
                "source": "disk",
            })
        return found

    def _event_evidence_items(self, event) -> list[dict]:
        items = [
            self._normalize_evidence(event.event_id, item)
            for item in list(event.detail.get("evidence", []) or [])
            if isinstance(item, dict)
        ]
        have = {
            (item.get("stage"), item.get("variant"), item.get("kind"))
            for item in items
        }
        for item in self._disk_evidence(event_id=event.event_id):
            item = self._normalize_evidence(event.event_id, item)
            key = (item.get("stage"), item.get("variant"), item.get("kind"))
            if key not in have:
                items.append(item)
                have.add(key)
        return items

    @staticmethod
    def _normalize_evidence(event_id: str, item: dict) -> dict:
        result = dict(item)
        result["variant"] = str(result.get("variant") or "privacy")
        default_status = "ready" if result.get("path") else "pending"
        status = str(result.get("status") or default_status).lower()
        result["status"] = (
            status if status in ("pending", "ready", "truncated", "missing")
            else "missing" if status in (
                "failed", "disabled", "corrupt", "unverified", "error")
            else "pending")
        if not result.get("evidence_id"):
            seed = "\0".join((
                event_id, str(result.get("stage") or "primary"),
                result["variant"], str(result.get("kind") or "snapshot")))
            result["evidence_id"] = (
                "evd_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24])
        return result

    def _event_with_evidence(self, event) -> dict:
        data = event.to_dict()
        data.setdefault("detail", {})["evidence"] = (
            self._event_evidence_items(event))
        return data

    @staticmethod
    def _privacy_verified(item: dict | None) -> bool:
        if not item:
            return False
        # Legacy evidence written before the privacy pipeline has no marker;
        # keep it viewable. Only an explicit processing failure is blocked.
        if "privacy_processed" not in item:
            return True
        return item.get("privacy_processed") is True

    @staticmethod
    def _export_source_uri(value: str) -> str:
        try:
            parsed = urlsplit(value)
            if parsed.scheme.lower() not in ("rtsp", "rtsps", "http", "https"):
                return value
            host = parsed.hostname
            if not host:
                return ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = parsed.port
            default_ports = {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}
            netloc = host if port == default_ports.get(parsed.scheme.lower()) else (
                f"{host}:{port}" if port is not None else host)
            return urlunsplit((parsed.scheme.lower(), netloc, parsed.path, "", ""))
        except ValueError:
            return ""

    def _event_evidence(self, event_id: str, qs: dict) -> None:
        actor = self._require_any_role()
        if actor is None:
            return
        ev = self.ctx.store.get(event_id)
        if ev is None:
            self._err("E_NOT_FOUND", "event_not_found", 404)
            return
        stage = qs.get("stage", [""])[0]
        evidence_id = qs.get("evidence_id", [""])[0]
        variant = qs.get("variant", ["privacy"])[0].lower() or "privacy"
        if variant not in ("privacy", "raw"):
            self._err("E_BAD_REQUEST", "invalid_evidence_variant", 400)
            return
        if variant == "raw" and actor != "admin":
            self._err("E_FORBIDDEN", "raw_evidence_requires_admin", 403)
            return
        items = [
            item for item in self._event_evidence_items(ev)
            if item.get("variant", "privacy") == variant
        ]
        if not stage and not evidence_id:
            clips = []
            for item in items:
                if item.get("kind") != "clip":
                    continue
                public = {
                    key: item[key] for key in (
                        "evidence_id", "variant", "stage", "kind", "status",
                        "sha256", "start_offset_s", "end_offset_s",
                        "start", "end", "actual_start", "actual_end",
                        "start_iso", "end_iso", "actual_start_iso",
                        "actual_end_iso", "source_uri", "privacy_processed",
                        "privacy_applied", "duration_s", "truncated", "error")
                    if key in item
                }
                public["url"] = (
                    f"/api/events/{quote(event_id, safe='')}/evidence?"
                    f"evidence_id={quote(str(item['evidence_id']), safe='')}"
                    f"&variant={variant}")
                public["reason_required"] = True
                clips.append(public)
            quality = (
                "ok" if clips and all(
                    item.get("status") == "ready" for item in clips)
                else "degraded"
            )
            self._ok({
                "event_id": event_id,
                "clips": clips,
                "quality": quality,
                "event_quality": dict(ev.quality or {}),
                "reason_required": True,
                "usage": "append &reason=<actual_reason> to clip url",
            })
            return
        reason = qs.get("reason", [""])[0].strip()
        if not reason:
            self._err("E_REASON_REQUIRED", "evidence_view_reason_required", 400)
            return
        item = next((
            entry for entry in items
            if (evidence_id and entry.get("evidence_id") == evidence_id)
            or (not evidence_id and entry.get("stage") == stage)), None)
        if (variant == "privacy" and item is not None
                and not self._privacy_verified(item)):
            self._err(
                "E_PRIVACY_NOT_VERIFIED", "privacy_not_verified", 409)
            return
        path = self._evidence_path(item) if item else None
        if path is None:
            self._err("E_EVIDENCE_NOT_FOUND", "evidence_not_found", 404)
            return
        if self.ctx.audit is not None:
            self.ctx.audit.log(actor, "evidence_view", event_id=event_id,
                               stage=item.get("stage"), reason=reason,
                               evidence_id=item.get("evidence_id"),
                               variant=variant)
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with path.open("rb") as stream:
            shutil.copyfileobj(stream, self.wfile)

    def _event_export(self, event_id: str, qs: dict) -> None:
        actor = self._require_any_role()
        if actor is None:
            return
        ev = self.ctx.store.get(event_id)
        if ev is None:
            self._err("E_NOT_FOUND", "event_not_found", 404)
            return
        reason = qs.get("reason", [""])[0].strip()
        if not reason:
            self._err(
                "E_REASON_REQUIRED", "evidence_export_reason_required", 400)
            return
        variant = qs.get("variant", ["privacy"])[0].lower() or "privacy"
        if variant not in ("privacy", "raw"):
            self._err("E_BAD_REQUEST", "invalid_evidence_variant", 400)
            return
        if variant == "raw" and actor != "admin":
            self._err("E_FORBIDDEN", "raw_evidence_requires_admin", 403)
            return

        evidence_files = []
        evidence_paths = []
        evidence_items = self._event_evidence_items(ev)
        if not evidence_items:
            self._err(
                "E_EVIDENCE_NOT_FOUND", "evidence_not_found", 404)
            return
        for index, item in enumerate(evidence_items, start=1):
            if item.get("variant", "privacy") != variant:
                continue
            if variant == "privacy" and not self._privacy_verified(item):
                continue
            path = self._evidence_path(item)
            if path is None:
                continue
            archive_path = f"evidence/{index:02d}_{path.name}"
            exported = {
                key: item[key] for key in (
                    "evidence_id", "variant", "stage", "kind", "status",
                    "error", "sha256", "start_offset_s", "end_offset_s",
                    "start", "end", "actual_start", "actual_end",
                    "duration_s", "truncated", "start_iso", "end_iso",
                    "actual_start_iso", "actual_end_iso", "source_uri",
                    "privacy_processed", "privacy_applied")
                if key in item
            }
            if "source_uri" in exported:
                exported["source_uri"] = self._export_source_uri(
                    str(exported["source_uri"]))
            evidence_files.append(exported | {"filename": archive_path})
            evidence_paths.append(path)

        if not evidence_files:
            if variant == "raw":
                self._err(
                    "E_EVIDENCE_NOT_FOUND", "raw_evidence_not_found", 404)
            else:
                self._err(
                    "E_PRIVACY_NOT_VERIFIED", "privacy_not_verified", 409)
            return
        event_data = ev.to_dict()
        event_data["evidence_ref"] = ""
        event_evidence = [
            evidence for evidence in
            event_data.get("detail", {}).get("evidence", [])
            if evidence.get("variant", "privacy") == variant
            if variant == "raw" or self._privacy_verified(evidence)
        ]
        event_data.setdefault("detail", {})["evidence"] = event_evidence
        for evidence in event_evidence:
            evidence.pop("path", None)
        metadata = {
            "event": event_data,
            "evidence_files": evidence_files,
            "export_reason": reason,
            "variant": variant,
        }
        with tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024,
                                           mode="w+b") as archive:
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("event_metadata.json",
                            json.dumps(metadata, ensure_ascii=False, indent=2))
                for entry, path in zip(evidence_files, evidence_paths):
                    zf.write(path, entry["filename"])
            archive.seek(0, os.SEEK_END)
            size = archive.tell()
            archive.seek(0)
            if self.ctx.audit is not None:
                self.ctx.audit.log(actor, "evidence_export", event_id=event_id,
                                   evidence_count=len(evidence_files),
                                   reason=reason, variant=variant)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            shutil.copyfileobj(archive, self.wfile)

    # ---------------- 路由 ----------------

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        qs = parse_qs(urlparse(self.path).query)
        if path in ("/", "/ui"):
            try:
                self._send_html(_UI_PATH.read_text(encoding="utf-8"))
            except OSError:
                self._err("E_NO_UI", "ui_not_found", 500)
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path == "/api/health":
            self._ok(self.ctx.health_snapshot())
            return
        if path == "/api/preview/stream":
            if self._require_any_role() is None:
                return
            camera_id = qs.get("camera_id", [""])[0]
            if not camera_id and len(self.ctx.site.cameras) == 1:
                camera_id = self.ctx.site.cameras[0].camera_id
            overlay = qs.get("overlay", ["0"])[0].lower() in (
                "1", "true", "yes", "on")
            wait = (self.ctx.preview_overlay_wait if overlay
                    else self.ctx.preview_wait)
            if not callable(wait):
                self._err("E_PREVIEW_NOT_READY", "preview_not_ready", 404)
            else:
                limiter = getattr(self.ctx, "preview_limiter", None)
                if limiter is not None and not limiter.acquire(camera_id):
                    self._err("E_PREVIEW_BUSY", "preview_stream_limit", 429)
                    return
                try:
                    overlay_acquired = False
                    if overlay and callable(self.ctx.preview_overlay_acquire):
                        try:
                            self.ctx.preview_overlay_acquire(camera_id)
                            overlay_acquired = True
                        except KeyError as exc:
                            self._err("E_NOT_FOUND", str(exc), 404)
                            return
                    try:
                        self._mjpeg_preview(camera_id, wait)
                    finally:
                        if (overlay_acquired
                                and callable(
                                    self.ctx.preview_overlay_release)):
                            self.ctx.preview_overlay_release(camera_id)
                finally:
                    if limiter is not None:
                        limiter.release(camera_id)
            return
        if path == "/api/preview":
            if self._require_any_role() is None:
                return
            camera_id = qs.get("camera_id", [""])[0]
            if not camera_id and len(self.ctx.site.cameras) == 1:
                camera_id = self.ctx.site.cameras[0].camera_id
            overlay = qs.get("overlay", ["0"])[0].lower() in (
                "1", "true", "yes", "on")
            payload = None
            overlay_acquired = False
            if overlay:
                if callable(self.ctx.preview_overlay_acquire):
                    try:
                        self.ctx.preview_overlay_acquire(camera_id)
                        overlay_acquired = True
                    except KeyError as exc:
                        self._err("E_NOT_FOUND", str(exc), 404)
                        return
                if callable(self.ctx.preview_overlay_wait):
                    item = self.ctx.preview_overlay_wait(
                        camera_id, 0, timeout=2.0)
                    if item is not None:
                        payload = (item["content_type"], item["payload"])
            elif callable(self.ctx.preview_frame):
                payload = self.ctx.preview_frame(camera_id)
            if overlay_acquired and callable(self.ctx.preview_overlay_release):
                self.ctx.preview_overlay_release(camera_id)
            if not payload:
                self._err("E_PREVIEW_NOT_READY", "preview_not_ready", 404)
            else:
                if isinstance(payload, tuple) and len(payload) == 2:
                    content_type, body = payload
                else:
                    content_type, body = "image/bmp", payload
                self._send_bytes(body, content_type)
            return
        if path == "/api/detections":
            if self._require_any_role() is None:
                return
            if not callable(self.ctx.detections_get):
                self._err("E_DETECTIONS_NOT_READY",
                          "detections_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            if not camera_id and len(self.ctx.site.cameras) == 1:
                camera_id = self.ctx.site.cameras[0].camera_id
            try:
                self._ok(self.ctx.detections_get(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/f03/status":
            if not callable(self.ctx.f03_status):
                self._err("E_F03_NOT_READY", "f03_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            try:
                self._ok(self.ctx.f03_status(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path.startswith("/api/replay/"):
            if self._require_any_role() is None:
                return
            if not callable(self.ctx.replay_get):
                self._err("E_REPLAY_NOT_READY", "replay_not_ready", 404)
                return
            job_id = path[len("/api/replay/"):].strip("/")
            if not job_id:
                self._err("E_BAD_REQUEST", "job_id_required", 400)
                return
            try:
                self._ok(self.ctx.replay_get(job_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/templates":
            if self._require_any_role() is None:
                return
            self._ok(list_templates())
            return
        if path.startswith("/api/templates/"):
            if self._require_any_role() is None:
                return
            template_id = unquote(
                path[len("/api/templates/"):].strip("/"))
            try:
                self._ok(template_detail(template_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/events":
            if self._require_any_role() is None:
                return
            try:
                page = int(qs.get("page", ["1"])[0])
                page_size = int(qs.get("page_size", ["50"])[0])
                items, total = self.ctx.store.query(
                    site_id=qs.get("site_id", [""])[0],
                    point_id=qs.get("point_id", [""])[0],
                    camera_id=qs.get("camera_id", [""])[0],
                    scenario=qs.get("scenario", [""])[0],
                    stage=qs.get("stage", [""])[0],
                    since=qs.get("since", [""])[0],
                    until=qs.get("until", [""])[0],
                    page=page,
                    page_size=page_size,
                    active=qs.get("active", ["0"])[0] in ("1", "true", "yes"),
                    ack=qs.get("ack", [""])[0],
                    disposition_status=qs.get("disposition_status", [""])[0],
                )
            except (TypeError, ValueError) as exc:
                self._err("E_BAD_REQUEST", str(exc), 400)
                return
            self._ok({
                "total": total, "page": page, "page_size": page_size,
                "total_pages": (total + page_size - 1) // page_size,
                "items": [self._event_with_evidence(e) for e in items],
            })
            return
        if path.startswith("/api/events/") and path.endswith("/evidence"):
            event_id = path[len("/api/events/"):-len("/evidence")].strip("/")
            self._event_evidence(event_id, qs)
            return
        if path.startswith("/api/events/") and path.endswith("/export"):
            event_id = path[len("/api/events/"):-len("/export")].strip("/")
            self._event_export(event_id, qs)
            return
        if path.startswith("/api/events/") and path.endswith("/notifications"):
            if self._require_any_role() is None:
                return
            records_get = getattr(self.ctx, "notification_records_get", None)
            if not callable(records_get):
                self._err("E_NOT_FOUND", "notification_records_not_ready", 404)
                return
            event_id = path[len("/api/events/"):-len("/notifications")].strip("/")
            if self.ctx.store.get(event_id) is None:
                self._err("E_NOT_FOUND", "event_not_found", 404)
                return
            try:
                limit = int(qs.get("limit", ["50"])[0])
            except ValueError:
                limit = 50
            self._ok({"event_id": event_id,
                      "items": records_get(event_id, limit)})
            return
        if path.startswith("/api/events/"):
            if self._require_any_role() is None:
                return
            ev = self.ctx.store.get(path.rsplit("/", 1)[-1])
            if ev is None:
                self._err("E_NOT_FOUND", "event_not_found", 404)
            else:
                self._ok(self._event_with_evidence(ev))
            return
        if path == "/api/signal/readback":
            if self._require_any_role() is None:
                return
            self._ok(self.ctx.gate.readback(qs.get("junction_id", [None])[0]))
            return
        if path == "/api/signal/requests":
            if self._require_any_role() is None:
                return
            try:
                page = max(1, int(qs.get("page", ["1"])[0]))
                page_size = min(200, max(
                    1, int(qs.get("page_size", ["50"])[0])))
                items, total = self.ctx.gate.query_requests(
                    request_id=qs.get("request_id", [""])[0],
                    junction_id=qs.get("junction_id", [""])[0],
                    approach_id=qs.get("approach_id", [""])[0],
                    status=qs.get("status", [""])[0],
                    page=page, page_size=page_size)
            except ValueError:
                self._err("E_BAD_REQUEST", "invalid_signal_request_query", 400)
                return
            self._ok({
                "total": total, "page": page, "page_size": page_size,
                "items": items,
            })
            return
        if path == "/api/config":
            if _config_ui_disabled(self):
                return
            if self._require_any_role() is None:
                return
            site = self.ctx.site
            self._ok({
                "site_id": site.site_id,
                "config_version": site.config_version,
                "config_path": self.ctx.config_path,
                "cameras": [c.camera_id for c in site.cameras],
                "camera_info": [
                    {"camera_id": c.camera_id, "width": c.width,
                     "height": c.height, "source": c.source}
                    for c in site.cameras
                ],
                "scenarios": [{"scenario": s.scenario, "camera_id": s.camera_id,
                               "rule_version": s.rule_version} for s in site.scenarios],
                "signal_mode": self.ctx.gate.mode,
            })
            return
        if path == "/api/config/draft":
            if _config_ui_disabled(self):
                return
            self._config_get_draft()
            return
        if path == "/api/config/versions":
            if _config_ui_disabled(self):
                return
            self._config_get_versions()
            return
        if path == "/api/config/approvals":
            if _config_ui_disabled(self):
                return
            role = self._config_role("config", "admin")
            if role is None:
                return
            if not self.ctx.config_path:
                self._err("E_CONFIG_NOT_READY", "config_path_not_available", 404)
                return
            data = approvals.list(
                self.ctx.config_path, qs.get("status", [None])[0])
            self.ctx.audit.log(
                role, "config_approvals_view", count=len(data["items"]))
            self._ok(data)
            return
        if path == "/api/zones":
            if self._require_any_role() is None:
                return
            if not callable(self.ctx.zones_get):
                self._err("E_ZONES_NOT_READY", "zones_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            try:
                self._ok(self.ctx.zones_get(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/thresholds":
            if self._require_any_role() is None:
                return
            if not callable(self.ctx.f01_thresholds_get):
                self._err("E_THRESHOLDS_NOT_READY",
                          "thresholds_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            try:
                self._ok(self.ctx.f01_thresholds_get(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/models":
            if self._require_any_role() is None:
                return
            if not callable(self.ctx.models_get):
                self._err("E_MODELS_NOT_READY", "models_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            try:
                self._ok(self.ctx.models_get(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/models/pose":
            if self._require_any_role() is None:
                return
            if not callable(self.ctx.pose_model_get):
                self._err("E_MODELS_NOT_READY", "models_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            try:
                self._ok(self.ctx.pose_model_get(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/audit":
            actor = self._require_any_role()
            if actor is None:
                return
            try:
                limit = int(qs.get("limit", ["100"])[0])
            except ValueError:
                limit = 100
            limit = max(1, min(limit, 1000))
            items = self.ctx.audit.tail(limit)
            self.ctx.audit.log(actor, "audit_view", limit=limit,
                               count=len(items))
            self._ok({"items": items})
            return
        if path == "/api/audit/export":
            actor = self._require_any_role()
            if actor is None:
                return
            try:
                with open(self.ctx.audit.path, "rb") as stream:
                    data = stream.read()
            except OSError:
                data = b""
            self.ctx.audit.log(actor, "audit_export", bytes=len(data))
            self._send_bytes(data, "application/x-ndjson")
            return
        if path == "/api/sources":
            try:
                self.ctx.auth.require(self._token(), "admin", "config")
            except AuthError as e:
                self._err("E_UNAUTHORIZED", str(e), 401)
                return
            if not callable(self.ctx.sources_get):
                self._err("E_SOURCES_NOT_READY", "sources_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            try:
                self._ok(self.ctx.sources_get(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/cameras":
            if self._require_any_role() is None:
                return
            if not callable(self.ctx.camera_assets_get):
                self._err("E_CAMERAS_NOT_READY", "cameras_not_ready", 404)
                return
            camera_id = qs.get("camera_id", [""])[0]
            try:
                self._ok(self.ctx.camera_assets_get(camera_id))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/rtsp-history":
            try:
                self.ctx.auth.require(self._token(), "admin", "config")
            except AuthError as exc:
                self._err("E_UNAUTHORIZED", str(exc), 401)
                return
            if not callable(self.ctx.rtsp_history_get):
                self._err("E_SOURCES_NOT_READY", "rtsp_history_not_ready", 404)
                return
            try:
                self._ok(self.ctx.rtsp_history_get(
                    qs.get("camera_id", [""])[0]))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            return
        if path == "/api/onvif/discover":
            try:
                self.ctx.auth.require(self._token(), "admin", "config")
            except AuthError as exc:
                self._err("E_UNAUTHORIZED", str(exc), 401)
                return
            if not callable(self.ctx.onvif_discover):
                self._err("E_ONVIF_NOT_READY", "onvif_not_ready", 404)
                return
            try:
                self._ok(self.ctx.onvif_discover(
                    float(qs.get("timeout_s", ["2"])[0]),
                    qs.get("interface", ["0.0.0.0"])[0]))
            except (OSError, ValueError) as exc:
                self._err("E_ONVIF_DISCOVERY", str(exc), 400)
            return
        if path == "/api/stream":
            if self._require_any_role() is None:
                return
            self._sse()
            return
        self._err("E_NOT_FOUND", "route_not_found", 404)

    def do_PUT(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/cameras":
            try:
                self.ctx.auth.require(self._token(), "admin", "config")
            except AuthError as exc:
                self._err("E_UNAUTHORIZED", str(exc), 401)
                return
            if not callable(self.ctx.camera_assets_put):
                self._err("E_CAMERAS_NOT_READY", "cameras_not_ready", 404)
                return
            camera_id = parse_qs(
                urlparse(self.path).query).get("camera_id", [""])[0]
            body = self._body()
            try:
                self._ok(self.ctx.camera_assets_put(
                    camera_id, body.get("asset", body)))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
            except ValueError as exc:
                self._err("E_BAD_CAMERA", str(exc), 400)
            return
        if path == "/api/config/draft":
            if _config_ui_disabled(self):
                return
            self._config_put_draft()
            return
        if path == "/api/models":
            self._put_model()
            return
        if path == "/api/models/pose":
            self._put_pose_model()
            return
        if path == "/api/signal/mode":
            self._put_signal_mode()
            return
        if path not in ("/api/zones", "/api/sources", "/api/thresholds"):
            self._err("E_NOT_FOUND", "route_not_found", 404)
            return
        try:
            self.ctx.auth.require(self._token(), "admin", "config")
        except AuthError as e:
            self._err("E_UNAUTHORIZED", str(e), 401)
            return
        qs = parse_qs(urlparse(self.path).query)
        camera_id = qs.get("camera_id", [""])[0]
        scenario = qs.get("scenario", [""])[0]
        if not camera_id or (path != "/api/thresholds" and not scenario):
            self._err("E_BAD_REQUEST", "camera_id_and_scenario_required", 400)
            return
        body = self._body()
        if path == "/api/thresholds":
            if not callable(self.ctx.f01_thresholds_put):
                self._err("E_THRESHOLDS_NOT_READY",
                          "thresholds_not_ready", 404)
                return
            try:
                data = self.ctx.f01_thresholds_put(
                    camera_id, scenario or "F01", body)
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
                return
            except ValueError as exc:
                self._err("E_BAD_THRESHOLD", str(exc), 400)
                return
            except OSError as exc:
                self._err("E_CONFIG_WRITE", str(exc), 500)
                return
            self._ok(data)
            return
        if path == "/api/zones":
            if not callable(self.ctx.zones_put):
                self._err("E_ZONES_NOT_READY", "zones_not_ready", 404)
                return
            try:
                data = self.ctx.zones_put(
                    camera_id, scenario, body.get("zones"))
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
                return
            except ValueError as exc:
                self._err("E_BAD_ZONE", str(exc), 400)
                return
            except OSError as exc:
                self._err("E_CONFIG_WRITE", str(exc), 500)
                return
            self._ok(data)
            return
        if not callable(self.ctx.sources_put):
            self._err("E_SOURCES_NOT_READY", "sources_not_ready", 404)
            return
        try:
            data = self.ctx.sources_put(camera_id, scenario, body)
        except KeyError as exc:
            self._err("E_NOT_FOUND", str(exc), 404)
            return
        except ValueError as exc:
            self._err("E_BAD_SOURCE", str(exc), 400)
            return
        except OSError as exc:
            self._err("E_CONFIG_WRITE", str(exc), 500)
            return
        self._ok(data)

    def _put_signal_mode(self) -> None:
        try:
            role = self.ctx.auth.require(self._token(), "admin", "config")
        except AuthError as exc:
            self._err("E_UNAUTHORIZED", str(exc), 401)
            return
        if not callable(self.ctx.signal_mode_set):
            self._err("E_SIGNAL_NOT_READY", "signal_not_ready", 404)
            return
        body = self._body()
        try:
            data = self.ctx.signal_mode_set(
                str(body.get("mode", "")),
                actor=role, reason=str(body.get("reason", "")))
        except ValueError as exc:
            self._err("E_BAD_SIGNAL_MODE", str(exc), 400)
            return
        self._ok(data)

    def _put_model(self) -> None:
        try:
            self.ctx.auth.require(self._token(), "admin", "config")
        except AuthError as e:
            self._err("E_UNAUTHORIZED", str(e), 401)
            return
        if not callable(self.ctx.models_put):
            self._err("E_MODELS_NOT_READY", "models_not_ready", 404)
            return
        qs = parse_qs(urlparse(self.path).query)
        camera_id = qs.get("camera_id", [""])[0]
        body = self._body()
        try:
            data = self.ctx.models_put(camera_id, body)
        except KeyError as exc:
            self._err("E_NOT_FOUND", str(exc), 404)
            return
        except ValueError as exc:
            self._err("E_BAD_MODEL", str(exc), 400)
            return
        except (OSError, RuntimeError) as exc:
            self._err("E_MODEL_SWITCH", str(exc), 500)
            return
        self._ok(data)

    def _put_pose_model(self) -> None:
        try:
            self.ctx.auth.require(self._token(), "admin", "config")
        except AuthError as e:
            self._err("E_UNAUTHORIZED", str(e), 401)
            return
        if not callable(self.ctx.pose_model_put):
            self._err("E_MODELS_NOT_READY", "models_not_ready", 404)
            return
        qs = parse_qs(urlparse(self.path).query)
        camera_id = qs.get("camera_id", [""])[0]
        body = self._body()
        try:
            data = self.ctx.pose_model_put(camera_id, body)
        except KeyError as exc:
            self._err("E_NOT_FOUND", str(exc), 404)
            return
        except ValueError as exc:
            self._err("E_BAD_MODEL", str(exc), 400)
            return
        except (OSError, RuntimeError) as exc:
            self._err("E_MODEL_SWITCH", str(exc), 500)
            return
        self._ok(data)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/onvif/probe":
            try:
                self.ctx.auth.require(self._token(), "admin", "config")
            except AuthError as exc:
                self._err("E_UNAUTHORIZED", str(exc), 401)
                return
            if not callable(self.ctx.onvif_probe):
                self._err("E_ONVIF_NOT_READY", "onvif_not_ready", 404)
                return
            body = self._body()
            try:
                self._ok(self.ctx.onvif_probe(
                    str(body.get("endpoint", "")),
                    str(body.get("username", "")),
                    str(body.get("password", ""))))
            except (OSError, ValueError, RuntimeError) as exc:
                self._err("E_ONVIF_PROBE", str(exc), 400)
            return
        if path == "/api/replay/run":
            try:
                self.ctx.auth.require(self._token(), "admin", "config")
            except AuthError as exc:
                self._err("E_UNAUTHORIZED", str(exc), 401)
                return
            if not callable(self.ctx.replay_start):
                self._err("E_REPLAY_NOT_READY", "replay_not_ready", 404)
                return
            try:
                self._send_json({
                    "ok": True,
                    "data": self.ctx.replay_start(self._body()),
                }, 202)
            except ValueError as exc:
                self._err("E_BAD_REPLAY", str(exc), 400)
            return
        if (path.startswith("/api/templates/")
                and path.endswith("/apply")):
            try:
                actor = self.ctx.auth.require(
                    self._token(), "admin", "config")
            except AuthError as exc:
                self._err("E_UNAUTHORIZED", str(exc), 401)
                return
            template_id = unquote(
                path[len("/api/templates/"):-len("/apply")].strip("/"))
            body = self._body()
            camera_id = str(body.get("camera_id", "")).strip()
            if not camera_id:
                self._err("E_BAD_REQUEST", "camera_id_required", 400)
                return
            try:
                data = apply_template(
                    self.ctx.config_path, actor, template_id, camera_id)
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
                return
            except (ValueError, OSError, TypeError) as exc:
                self._err("E_TEMPLATE_APPLY", str(exc), 400)
                return
            self.ctx.audit.log(
                actor, "template_apply", template_id=template_id,
                camera_id=camera_id, published=False)
            self._ok(data)
            return
        if path == "/api/reload":
            try:
                self.ctx.auth.require(self._token(), "admin", "config")
            except AuthError as e:
                self._err("E_UNAUTHORIZED", str(e), 401)
                return
            if not callable(self.ctx.models_reload):
                self._err("E_MODELS_NOT_READY", "models_not_ready", 404)
                return
            try:
                data = self.ctx.models_reload(self._body())
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
                return
            except ValueError as exc:
                self._err("E_BAD_MODEL", str(exc), 400)
                return
            except (OSError, RuntimeError) as exc:
                self._err("E_MODEL_SWITCH", str(exc), 500)
                return
            self._ok(data)
            return
        if path == "/api/detect/image":
            self._detect_image()
            return
        if path in ("/api/f03/manual-crossing", "/api/f03/takeover"):
            body = self._body()
            qs = parse_qs(urlparse(self.path).query)
            camera_id = (qs.get("camera_id", [""])[0]
                         or str(body.get("camera_id", "")))
            try:
                if path.endswith("manual-crossing"):
                    if not callable(self.ctx.f03_manual_crossing):
                        raise RuntimeError("f03_not_ready")
                    data = self.ctx.f03_manual_crossing(camera_id, body)
                else:
                    if not callable(self.ctx.f03_takeover):
                        raise RuntimeError("f03_not_ready")
                    data = self.ctx.f03_takeover(camera_id, body)
            except KeyError as exc:
                self._err("E_NOT_FOUND", str(exc), 404)
                return
            except ValueError as exc:
                self._err("E_BAD_REQUEST", str(exc), 400)
                return
            except RuntimeError as exc:
                self._err("E_F03_NOT_READY", str(exc), 404)
                return
            self._ok(data)
            return
        if path in ("/api/config/publish", "/api/config/rollback"):
            if _config_ui_disabled(self):
                return
            self._config_action(path.rsplit("/", 1)[-1])
            return
        if path.startswith("/api/config/"):
            if _config_ui_disabled(self):
                return
            if self._config_workflow(path):
                return
        if path == "/api/sources/upload":
            self._upload_video()
            return
        if path.startswith("/api/events/") and path.endswith("/ack"):
            try:
                role = self.ctx.auth.require(self._token(), "duty", "admin")
            except AuthError as e:
                self._err("E_UNAUTHORIZED", str(e), 401)
                return
            event_id = path[len("/api/events/"):-len("/ack")]
            body = self._body()
            try:
                ev = self.ctx.manager.ack(event_id, by=body.get("by") or role,
                                          note=body.get("note", ""), result=body.get("result") or "ack")
            except KeyError:
                self._err("E_NOT_FOUND", "event_not_found", 404)
                return
            except ValueError as e:
                self._err("E_BAD_REQUEST", str(e), 400)
                return
            self._ok(ev.to_dict())
            return
        self._err("E_NOT_FOUND", "route_not_found", 404)

    def _detect_image(self) -> None:
        if not callable(self.ctx.image_detect):
            self._err("E_IMAGE_DETECT_NOT_READY",
                      "image_detect_not_ready", 404)
            return
        filename = unquote(self.headers.get("X-Filename") or "upload.jpg")
        declared = int(self.headers.get("Content-Length") or 0)
        if declared <= 0 or declared > MAX_IMAGE_BYTES:
            self._err("E_BAD_IMAGE", "image_size_invalid", 400)
            return
        data = self.rfile.read(declared)
        try:
            result = self.ctx.image_detect(data, filename)
        except ValueError as exc:
            self._err("E_BAD_IMAGE", str(exc), 400)
            return
        except RuntimeError as exc:
            self._err("E_IMAGE_DETECT", str(exc), 500)
            return
        self._ok(result)

    def _upload_video(self) -> None:
        try:
            self.ctx.auth.require(self._token(), "admin", "config")
        except AuthError as e:
            self._err("E_UNAUTHORIZED", str(e), 401)
            return
        filename = self.headers.get("X-Filename")
        declared = int(self.headers.get("Content-Length") or 0)
        if not filename or declared <= 0 or declared > MAX_VIDEO_BYTES:
            self._err("E_BAD_REQUEST", "video_upload_invalid", 400)
            return
        try:
            target = safe_video_path(unquote(filename))
        except ValueError as exc:
            self._err("E_BAD_REQUEST", str(exc), 400)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        index_path = _video_upload_index(target)
        written = 0
        handle, tmp_name = tempfile.mkstemp(
            prefix=".upload-", suffix=".part", dir=str(target.parent))
        try:
            with os.fdopen(handle, "wb") as stream:
                while written < declared:
                    chunk = self.rfile.read(min(1024 * 1024,
                                                declared - written))
                    if not chunk:
                        raise ConnectionError("upload_truncated")
                    stream.write(chunk)
                    written += len(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            digest = _hash_file(Path(tmp_name))
            index = _load_video_upload_index(index_path)
            cached = index.get(digest)
            cached_path = Path(str(cached.get("path", ""))) \
                if isinstance(cached, dict) else None
            if (cached_path is not None and cached_path.is_file()
                    and cached_path.stat().st_size == written):
                os.unlink(tmp_name)
                target = cached_path
                reused = True
                if isinstance(cached, dict):
                    cached["last_used_at"] = time.strftime(
                        "%Y-%m-%dT%H:%M:%S%z")
                    cached["use_count"] = int(cached.get("use_count", 1)) + 1
                    index[digest] = cached
                    _save_video_upload_index(index_path, index)
            else:
                suffix = target.suffix.lower()
                target = target.parent / f"{digest[:16]}{suffix}"
                os.replace(tmp_name, target)
                index[digest] = {
                    "path": str(target), "filename": unquote(filename),
                    "bytes": written, "created_at": time.strftime(
                        "%Y-%m-%dT%H:%M:%S%z"),
                    "last_used_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "use_count": 1,
                }
                _save_video_upload_index(index_path, index)
                reused = False
        except Exception as exc:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            self._err("E_UPLOAD_FAILED", str(exc), 500)
            return
        if supports_file_hw_decode(str(target)):
            playback = {
                "status": "ready", "path": str(target),
                "proxy": False, "reason": "hardware_decode",
            }
        else:
            playback = start_playback_video(str(target), fps=10.0)
        self._send_json({
            "ok": True,
            "data": {
                "path": playback["path"],
                "original_path": str(target),
                "bytes": written,
                "filename": Path(playback["path"]).name,
                "playback_proxy": playback,
                "sha256": digest,
                "reused": reused,
            },
        })

    def _config_write_guard(self) -> str | None:
        try:
            return self.ctx.auth.require(self._token(), "admin", "config")
        except AuthError as e:
            self._auth_error(e)
            return None

    def _config_role(self, *roles: str) -> str | None:
        try:
            return self.ctx.auth.require(self._token(), *roles)
        except AuthError as exc:
            self._auth_error(exc)
            return None

    def _config_workflow(self, path: str) -> bool:
        routes = {
            "/api/config/import/preview": ("config", "admin"),
            "/api/config/import/apply": ("config", "admin"),
            "/api/config/copy": ("config", "admin"),
            "/api/config/approval/submit": ("config", "admin"),
        }
        approval_action = None
        approval_id = ""
        if path.startswith("/api/config/approval/"):
            tail = path[len("/api/config/approval/"):].strip("/").split("/")
            if len(tail) == 2 and tail[1] in ("approve", "reject"):
                approval_id, approval_action = tail
        if path not in routes and approval_action is None:
            return False
        role = self._config_role(
            *(("admin",) if approval_action else routes[path]))
        if role is None:
            return True
        if not self.ctx.config_path:
            self._err("E_CONFIG_NOT_READY", "config_path_not_available", 404)
            return True
        body = self._body()
        operation = path.rsplit("/", 1)[-1]
        try:
            if path == "/api/config/import/preview":
                if not isinstance(body.get("payload"), dict):
                    raise ValueError("payload_required")
                mapping = body.get("camera_mapping")
                if mapping is not None and not isinstance(mapping, dict):
                    raise ValueError("camera_mapping_must_be_object")
                data = imports.preview(
                    self.ctx.config_path, body["payload"], mapping)
            elif path == "/api/config/import/apply":
                preview_id = str(body.get("preview_id", "")).strip()
                if not preview_id:
                    raise ValueError("preview_id_required")
                data = imports.apply(self.ctx.config_path, role, preview_id)
            elif path == "/api/config/copy":
                required = ("scenario", "source_camera_id", "target_camera_id")
                if any(not str(body.get(key, "")).strip() for key in required):
                    raise ValueError("scenario_source_target_required")
                data = copy_scenario_config(
                    self.ctx.config_path, role, str(body["scenario"]),
                    str(body["source_camera_id"]),
                    str(body["target_camera_id"]),
                    bool(body.get("include_calendar", False)))
            elif path == "/api/config/approval/submit":
                data = approvals.submit(self.ctx.config_path, role)
            elif approval_action == "approve":
                data = approvals.approve(
                    self.ctx.config_path, approval_id, role, role)
            else:
                data = approvals.reject(
                    self.ctx.config_path, approval_id, role, role,
                    str(body.get("reason", "")))
        except PermissionError as exc:
            self.ctx.audit.log(
                role, f"config_{operation}_failed", error=str(exc))
            self._err("E_FORBIDDEN", str(exc), 403)
            return True
        except (ValueError, OSError, TypeError) as exc:
            message = str(exc)
            conflict = any(word in message for word in (
                "not_pending", "not_approved", "changed_since",
                "approval_not_found", "not_found_or_expired",
                "hash_mismatch"))
            self.ctx.audit.log(
                role, f"config_{operation}_failed", error=message)
            self._err("E_CONFIG_CONFLICT" if conflict else "E_BAD_REQUEST",
                      message, 409 if conflict else 400)
            return True
        self.ctx.audit.log(role, f"config_{operation}", **{
            key: data[key] for key in (
                "preview_id", "approval_id", "scenario",
                "source_camera_id", "target_camera_id", "status")
            if isinstance(data, dict) and key in data})
        self._ok(data)
        return True

    def _config_get_draft(self) -> None:
        if _config_ui_disabled(self):
            return
        if self._require_any_role() is None:
            return
        if not self.ctx.config_path:
            self._err("E_CONFIG_NOT_READY", "config_path_not_available", 404)
            return
        draft = get_draft(self.ctx.config_path)
        self._ok({
            "exists": draft is not None,
            "payload": draft or get_current_payload(self.ctx.config_path),
        })

    def _config_get_versions(self) -> None:
        if _config_ui_disabled(self):
            return
        if self._require_any_role() is None:
            return
        if not self.ctx.config_path:
            self._err("E_CONFIG_NOT_READY", "config_path_not_available", 404)
            return
        self._ok(list_versions(self.ctx.config_path))

    def _config_put_draft(self) -> None:
        if _config_ui_disabled(self):
            return
        role = self._config_write_guard()
        if role is None:
            return
        if not self.ctx.config_path:
            self._err("E_CONFIG_NOT_READY", "config_path_not_available", 404)
            return
        body = self._body()
        payload = body.get("payload")
        if payload is None:
            payload = body
        try:
            data = save_draft(self.ctx.config_path, role, payload)
        except (ValueError, OSError, TypeError) as exc:
            self.ctx.audit.log(
                role, "config_draft_failed",
                config_path=self.ctx.config_path, error=str(exc))
            self._err("E_CONFIG_DRAFT", str(exc), 400)
            return
        self.ctx.audit.log(
            role, "config_draft",
            config_path=self.ctx.config_path,
            draft_version=data.get("version") if isinstance(data, dict) else "")
        self._ok(data)

    def _config_action(self, action: str) -> None:
        if _config_ui_disabled(self):
            return
        role = self._config_role("admin")
        if role is None:
            return
        if not self.ctx.config_path:
            self._err("E_CONFIG_NOT_READY", "config_path_not_available", 404)
            return
        body = self._body()
        operator = str(body.get("operator", "")).strip()
        try:
            if action == "publish":
                approval_id = str(body.get("approval_id", "")).strip()
                if not approval_id:
                    raise ValueError("approval_id_required")
                with config_transaction():
                    data = approvals.idempotent_result(
                        self.ctx.config_path, approval_id)
                    if data is None:
                        approval = approvals.validate(
                            self.ctx.config_path, approval_id)
                        snapshot = snapshot_config_state(self.ctx.config_path)
                        try:
                            data = publish(self.ctx.config_path, role)
                            data["approval_id"] = approval["approval_id"]
                            if self.ctx.config_reload:
                                self.ctx.config_reload(role)
                            approvals.consume_success(
                                self.ctx.config_path, approval_id, role,
                                approval["draft_sha256"], data)
                        except Exception:
                            restore_config_state(
                                self.ctx.config_path, snapshot)
                            if self.ctx.config_reload:
                                self.ctx.config_reload(role)
                            raise
            else:
                version = str(body.get("version", ""))
                if not version:
                    raise ValueError("version_required")
                with config_transaction():
                    snapshot = snapshot_config_state(self.ctx.config_path)
                    try:
                        data = rollback(self.ctx.config_path, role, version)
                        if self.ctx.config_reload:
                            self.ctx.config_reload(role)
                    except Exception:
                        restore_config_state(self.ctx.config_path, snapshot)
                        if self.ctx.config_reload:
                            self.ctx.config_reload(role)
                        raise
        except Exception as exc:
            message = str(exc)
            conflict = action == "publish" and any(
                word in message for word in (
                    "not_approved", "changed_since", "approval_not_found"))
            self.ctx.audit.log(
                role, f"config_{action}_failed",
                config_path=self.ctx.config_path, role=role,
                operator=operator, error=message)
            self._err("E_CONFIG_CONFLICT" if conflict else "E_CONFIG_ACTION",
                      message, 409 if conflict else 400)
            return
        self.ctx.audit.log(role, f"config_{action}",
                       config_path=self.ctx.config_path, role=role,
                       operator=operator, **data)
        self._ok(data)

    # ---------------- SSE ----------------

    def _preview_client_closed(self) -> bool:
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return True

    def _mjpeg_preview(self, camera_id: str, wait) -> None:
        boundary = b"frame"
        limiter = getattr(self.ctx, "preview_limiter", None)
        stall_timeout = float(getattr(limiter, "stall_timeout_s", 15.0))
        last_frame_at = time.monotonic()
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Stream-Idle-Timeout", str(int(stall_timeout)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.connection.settimeout(10.0)
        except OSError:
            pass
        last_seq = 0
        try:
            while True:
                if self._preview_client_closed():
                    break
                idle_s = time.monotonic() - last_frame_at
                item = wait(
                    camera_id, last_seq,
                    timeout=min(1.0, max(0.1, stall_timeout - idle_s)))
                if item is None:
                    if time.monotonic() - last_frame_at >= stall_timeout:
                        print(
                            f"[preview] {camera_id} no new frame for "
                            f"{stall_timeout:g}s; closing stream",
                            flush=True)
                        break
                    continue
                last_frame_at = time.monotonic()
                last_seq = int(item["seq"])
                payload = item["payload"]
                headers = (
                    b"--frame\r\n"
                    + b"Content-Type: "
                    + str(item["content_type"]).encode("ascii")
                    + b"\r\nContent-Length: "
                    + str(len(payload)).encode("ascii")
                    + b"\r\nX-Frame-Seq: "
                    + str(last_seq).encode("ascii")
                    + b"\r\nX-Frame-Age-Ms: "
                    + str(item.get("age_ms", 0)).encode("ascii")
                    + b"\r\n\r\n"
                )
                self.wfile.write(headers)
                self.wfile.write(payload)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (TimeoutError, OSError) as exc:
            print(
                f"[preview] {camera_id} stream error "
                f"{type(exc).__name__}: {exc}", flush=True)

    def _sse(self) -> None:
        q = self.ctx.manager.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"retry: 3000\n:connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    ev = q.get(timeout=15)
                    data = json.dumps(ev, ensure_ascii=False)
                    self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                except queue.Empty:
                    self.wfile.write(b":keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            self.ctx.manager.unsubscribe(q)


class ApiServer:
    def __init__(self, ctx: ApiContext, host: str = "127.0.0.1", port: int = 8080):
        limiter, max_workers = configured_guards()
        ctx.preview_limiter = limiter
        ctx.health_snapshot = with_runtime_metrics(
            ctx.health_snapshot, limiter)
        handler = type("BoundHandler", (_Handler,), {"ctx": ctx})
        self._httpd = BoundedThreadingHTTPServer(
            (host, port), handler, max_workers=max_workers)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    def start(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.2}, daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        self._httpd.serve_forever(poll_interval=0.2)

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
