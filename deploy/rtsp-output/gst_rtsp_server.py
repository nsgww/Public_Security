#!/usr/bin/env python3
"""Publish F01-F03 MJPEG overlays as H.264 RTSP streams."""
from __future__ import annotations

import os
import signal
import sys

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstRtspServer", "1.0")
from gi.repository import GLib, Gst, GstRtspServer  # noqa: E402


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def add_stream(server, mount_points, prefix: str, *,
               default_port: int, default_camera: str,
               default_mount: str) -> str:
    host = os.environ.get(f"{prefix}_HOST", "127.0.0.1")
    port = env_int(f"{prefix}_PORT", default_port)
    camera_id = os.environ.get(f"{prefix}_CAMERA_ID", default_camera)
    token = os.environ.get(f"{prefix}_PREVIEW_TOKEN", "demo-duty-token")
    mount = os.environ.get(f"{prefix}_RTSP_MOUNT", default_mount)
    width = env_int(f"{prefix}_RTSP_WIDTH", 1920)
    height = env_int(f"{prefix}_RTSP_HEIGHT", 1080)
    fps = env_int(f"{prefix}_RTSP_FPS", 15)
    bitrate = env_int(f"{prefix}_RTSP_BITRATE", 6000000)

    preview_url = (
        f"http://{host}:{port}/api/preview/stream"
        f"?camera_id={camera_id}&overlay=1&token={token}"
    )
    factory = GstRtspServer.RTSPMediaFactory()
    factory.set_shared(True)
    if hasattr(factory, "set_stop_on_disconnect"):
        factory.set_stop_on_disconnect(True)
    factory.set_latency(100)
    factory.set_do_retransmission(False)
    factory.set_suspend_mode(GstRtspServer.RTSPSuspendMode.NONE)

    pipeline = (
        f'( souphttpsrc location="{preview_url}" is-live=true do-timestamp=true '
        f'! multipartdemux ! jpegdec '
        f'! videoconvert ! videoscale ! videorate '
        f'! video/x-raw,format=I420,width={width},height={height},framerate={fps}/1 '
        f'! openh264enc rate-control=bitrate bitrate={bitrate} '
        f'max-bitrate={bitrate} complexity=0 gop-size=30 '
        f'! h264parse config-interval=1 '
        f'! rtph264pay name=pay0 pt=96 config-interval=1 )'
    )
    factory.set_launch(pipeline)
    mount_points.add_factory(mount, factory)
    return mount


def main() -> int:
    Gst.init(None)

    rtsp_port = env_int("F01_RTSP_PORT", 8554)

    server = GstRtspServer.RTSPServer()
    server.set_service(str(rtsp_port))
    server.set_address("0.0.0.0")
    mount_points = server.get_mount_points()
    streams = (
        ("F01", 18101, "cam-f01", "/f01-overlay"),
        ("F02", 18102, "cam-f02", "/f02-overlay"),
        ("F03", 18103, "cam-f03", "/f03-overlay"),
    )
    mounts = [
        add_stream(
            server, mount_points, prefix, default_port=port,
            default_camera=camera, default_mount=mount)
        for prefix, port, camera, mount in streams
    ]
    if server.attach(None) == 0:
        print(
            f"Detection RTSP output failed to bind 0.0.0.0:{rtsp_port}",
            file=sys.stderr, flush=True)
        return 1

    for mount in mounts:
        print(
            f"Detection RTSP output ready: rtsp://0.0.0.0:{rtsp_port}{mount}",
            flush=True,
        )

    loop = GLib.MainLoop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.quit())
    loop.run()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Detection RTSP output failed: {exc}", file=sys.stderr, flush=True)
        raise
