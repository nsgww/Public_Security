"""本地 Web API：REST + SSE，stdlib 实现（板上零额外依赖）。

路由与鉴权见 docs/02-接口契约.md。统一响应包 {"ok": ...}。
Demo 阶段 HTTP + X-Token；生产切 HTTPS + 验签，路由与契约不变。
"""
from __future__ import annotations

import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..platform.auth import AuthError

_UI_PATH = Path(__file__).resolve().parent / "web" / "index.html"


class ApiContext:
    """API 层对编排层的只读依赖集合（避免反向依赖 app）。"""

    def __init__(self, *, site, store, manager, gate, auth, audit,
                 health_snapshot, config_path: str = "", preview_frame=None,
                 preview_wait=None, zones_get=None, zones_put=None,
                 sources_get=None, sources_put=None):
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
        self.zones_get = zones_get
        self.zones_put = zones_put
        self.sources_get = sources_get
        self.sources_put = sources_put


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
            self._err("E_UNAUTHORIZED", str(e), 401)
            return None

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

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
            if not callable(self.ctx.preview_wait):
                self._err("E_PREVIEW_NOT_READY", "preview_not_ready", 404)
            else:
                self._mjpeg_preview(camera_id)
            return
        if path == "/api/preview":
            if self._require_any_role() is None:
                return
            camera_id = qs.get("camera_id", [""])[0]
            if not camera_id and len(self.ctx.site.cameras) == 1:
                camera_id = self.ctx.site.cameras[0].camera_id
            payload = (self.ctx.preview_frame(camera_id)
                       if callable(self.ctx.preview_frame) else None)
            if not payload:
                self._err("E_PREVIEW_NOT_READY", "preview_not_ready", 404)
            else:
                if isinstance(payload, tuple) and len(payload) == 2:
                    content_type, body = payload
                else:
                    content_type, body = "image/bmp", payload
                self._send_bytes(body, content_type)
            return
        if path == "/api/events":
            if self._require_any_role() is None:
                return
            items, total = self.ctx.store.query(
                site_id=qs.get("site_id", [""])[0],
                scenario=qs.get("scenario", [""])[0],
                stage=qs.get("stage", [""])[0],
                since=qs.get("since", [""])[0],
                until=qs.get("until", [""])[0],
                page=int(qs.get("page", ["1"])[0]),
                page_size=int(qs.get("page_size", ["50"])[0]),
            )
            self._ok({"total": total, "items": [e.to_dict() for e in items]})
            return
        if path.startswith("/api/events/"):
            if self._require_any_role() is None:
                return
            ev = self.ctx.store.get(path.rsplit("/", 1)[-1])
            if ev is None:
                self._err("E_NOT_FOUND", "event_not_found", 404)
            else:
                self._ok(ev.to_dict())
            return
        if path == "/api/signal/readback":
            if self._require_any_role() is None:
                return
            self._ok(self.ctx.gate.readback(qs.get("junction_id", [None])[0]))
            return
        if path == "/api/config":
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
        if path == "/api/stream":
            if self._require_any_role() is None:
                return
            self._sse()
            return
        self._err("E_NOT_FOUND", "route_not_found", 404)

    def do_PUT(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in ("/api/zones", "/api/sources"):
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
        if not camera_id or not scenario:
            self._err("E_BAD_REQUEST", "camera_id_and_scenario_required", 400)
            return
        body = self._body()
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

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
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
                                          note=body.get("note", ""))
            except KeyError:
                self._err("E_NOT_FOUND", "event_not_found", 404)
                return
            except ValueError as e:
                self._err("E_BAD_REQUEST", str(e), 400)
                return
            self._ok(ev.to_dict())
            return
        self._err("E_NOT_FOUND", "route_not_found", 404)

    # ---------------- SSE ----------------

    def _mjpeg_preview(self, camera_id: str) -> None:
        boundary = b"frame"
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        last_seq = 0
        try:
            while True:
                item = self.ctx.preview_wait(camera_id, last_seq, timeout=5.0)
                if item is None:
                    continue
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
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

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
        handler = type("BoundHandler", (_Handler,), {"ctx": ctx})
        self._httpd = ThreadingHTTPServer((host, port), handler)
        self._httpd.daemon_threads = True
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
