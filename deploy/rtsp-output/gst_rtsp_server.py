#!/usr/bin/env python3
"""Publish the F01 MJPEG overlay as an H.264 RTSP stream."""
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


def main() -> int:
    Gst.init(None)

    host = os.environ.get("F01_HOST", "127.0.0.1")
    port = env_int("F01_PORT", 18101)
    camera_id = os.environ.get("F01_CAMERA_ID", "cam-f01")
    token = os.environ.get("F01_PREVIEW_TOKEN", "demo-duty-token")
    rtsp_port = env_int("F01_RTSP_PORT", 8554)
    mount = os.environ.get("F01_RTSP_MOUNT", "/f01-overlay")
    width = env_int("F01_RTSP_WIDTH", 640)
    height = env_int("F01_RTSP_HEIGHT", 480)
    fps = env_int("F01_RTSP_FPS", 10)

    preview_url = (
        f"http://{host}:{port}/api/preview/stream"
        f"?camera_id={camera_id}&overlay=1&token={token}"
    )

    server = GstRtspServer.RTSPServer()
    server.set_service(str(rtsp_port))
    server.set_address("0.0.0.0")

    factory = GstRtspServer.RTSPMediaFactory()
    factory.set_shared(False)
    factory.set_latency(100)
    factory.set_do_retransmission(False)
    factory.set_suspend_mode(GstRtspServer.RTSPSuspendMode.NONE)

    pipeline = (
        f'( souphttpsrc location="{preview_url}" is-live=true do-timestamp=true '
        f'! multipartdemux ! jpegdec '
        f'! videoconvert ! videoscale ! videorate '
        f'! video/x-raw,format=I420,width={width},height={height},framerate={fps}/1 '
        f'! openh264enc ! h264parse config-interval=1 '
        f'! rtph264pay name=pay0 pt=96 config-interval=1 )'
    )
    factory.set_launch(pipeline)

    server.get_mount_points().add_factory(mount, factory)
    server.attach(None)

    print(
        f"F01 RTSP output ready: rtsp://0.0.0.0:{rtsp_port}{mount}",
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
        print(f"F01 RTSP output failed: {exc}", file=sys.stderr, flush=True)
        raise
