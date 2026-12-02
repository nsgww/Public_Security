#!/usr/bin/env python3
"""RTSP H.264 to WebRTC bridge for low-latency browser preview."""
from __future__ import annotations

import argparse
import asyncio
import base64
import fractions
import io
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import av
from aiohttp import web
from aiortc import RTCPeerConnection, RTCRtpSender, RTCSessionDescription
from aiortc.mediastreams import MediaStreamTrack

H264_CODEC = None
TIME_BASE = fractions.Fraction(1, 90000)


class RtspVideoTrack(MediaStreamTrack):
    """Decode an RTSP camera into frames for the built-in H.264 encoder."""

    kind = "video"

    def __init__(self, url: str, fps: int = 25, width: int = 0,
                 height: int = 0):
        super().__init__()
        self.url = url
        self.fps = fps or 25
        self.width = width
        self.height = height
        self._queue: asyncio.Queue = asyncio.Queue()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _command(self) -> list[str]:
        if not self.url.startswith("rtsp"):
            return [
                "ffmpeg", "-nostdin", "-v", "error",
                "-re", "-i", self.url, "-an",
                "-vf", f"scale={self.width}:{self.height},fps={self.fps}",
                "-f", "rawvideo", "-pix_fmt", "yuv420p", "-",
            ]
        command = [
            "ffmpeg", "-nostdin", "-v", "error",
            "-rtsp_transport", "tcp",
            "-i", self.url, "-an",
        ]
        filters = []
        if self.width and self.height:
            filters.append(f"scale={self.width}:{self.height}")
        filters.append(f"fps={self.fps}")
        command += ["-vf", ",".join(filters), "-f", "rawvideo",
                    "-pix_fmt", "yuv420p", "-"]
        return command

    def _run(self) -> None:
        loop = self._loop
        try:
            self._proc = subprocess.Popen(
                self._command(), stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
            container = av.open(
                self._proc.stdout, format="rawvideo",
                options={"video_size": f"{self.width}x{self.height}",
                         "pix_fmt": "yuv420p"})
            for frame in container.decode(video=0):
                asyncio.run_coroutine_threadsafe(
                    self._queue.put(frame), loop)
        except Exception:
            pass
        finally:
            asyncio.run_coroutine_threadsafe(
                self._queue.put(None), loop)

    async def recv(self):
        if self._thread is None:
            self._loop = asyncio.get_event_loop()
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="h264-rtsp")
            self._thread.start()
        packet = await self._queue.get()
        if packet is None:
            self.stop()
            raise av.FFmpegError("rtsp_closed", "RTSP 读取结束")
        return packet

    def stop(self) -> None:
        super().stop()
        if self._proc is not None:
            try:
                self._proc.kill()
            except OSError:
                pass
            self._proc = None


class SnapshotTrack(MediaStreamTrack):
    """Poll a PSIA JPEG snapshot endpoint and emit the latest frame."""

    kind = "video"

    def __init__(self, url: str, fps: int = 4, workers: int = 3):
        super().__init__()
        self.url = url
        self.fps = fps or 4
        self.workers = max(1, workers)
        self._latest = None
        self._condition = threading.Condition()
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        parts = urlsplit(url)
        self._headers = {}
        clean_url = url
        if parts.username:
            credentials = (f"{parts.username}:{parts.password or ''}"
                           .encode("utf-8"))
            self._headers["Authorization"] = (
                "Basic " + base64.b64encode(credentials).decode("ascii"))
            host = parts.hostname or ""
            if parts.port:
                host = f"{host}:{parts.port}"
            clean_url = urlunsplit(parts._replace(netloc=host))
        self._clean_url = clean_url

    def _fetch(self) -> None:
        while not self._stop.is_set():
            try:
                request = urllib.request.Request(
                    self._clean_url, headers=self._headers)
                with urllib.request.urlopen(request, timeout=5) as response:
                    data = response.read()
                container = av.open(io.BytesIO(data))
                frame = next(container.decode(video=0))
                frame = frame.reformat(format="yuv420p")
                with self._condition:
                    self._latest = frame
                    self._condition.notify_all()
            except Exception:
                time.sleep(0.2)

    async def recv(self):
        if not self._threads:
            for index in range(self.workers):
                thread = threading.Thread(
                    target=self._fetch, daemon=True,
                    name=f"snapshot-{index}")
                thread.start()
                self._threads.append(thread)
        started = time.monotonic()
        frame = None
        while frame is None:
            with self._condition:
                self._condition.wait(timeout=1.0)
                frame = self._latest
        wait = 1.0 / self.fps - (time.monotonic() - started)
        if wait > 0:
            await asyncio.sleep(wait)
        return frame

    def stop(self) -> None:
        super().stop()
        self._stop.set()


INDEX = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>K3 WebRTC Preview</title></head>
<body>
<h3>K3 WebRTC Preview</h3>
<video id="video" autoplay playsinline muted controls
       style="width:100%;max-width:960px;background:#000"></video>
<pre id="log"></pre>
<script>
const params = new URLSearchParams(location.search);
const url = params.get('url');
const width = Number(params.get('width') || 0);
const height = Number(params.get('height') || 0);
const fps = Number(params.get('fps') || 0);
const log = document.getElementById('log');
const video = document.getElementById('video');
const pc = new RTCPeerConnection({iceServers: []});
pc.addTransceiver('video', {direction: 'recvonly'});
let remoteReady = false;
const pendingCandidates = [];
pc.ontrack = (event) => { video.srcObject = event.streams[0]; };
pc.onicecandidate = async (event) => {
  if (!event.candidate) return;
  const candidate = event.candidate.toJSON();
  if (!remoteReady) {
    pendingCandidates.push(candidate);
    return;
  }
  await fetch('/candidate', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(candidate)
  });
};
async function start() {
  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);
  const response = await fetch('/offer', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({sdp: pc.localDescription.sdp,
                          type: pc.localDescription.type,
                          url: url, width: width, height: height, fps: fps})
  });
  if (!response.ok) {
    throw new Error(`${response.status} ${await response.text()}`);
  }
  const answer = await response.json();
  await pc.setRemoteDescription(new RTCSessionDescription(answer));
  remoteReady = true;
  for (const candidate of pendingCandidates) {
    await fetch('/candidate', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(candidate)
    });
  }
  pendingCandidates.length = 0;
  log.textContent = 'WebRTC connected';
}
start().catch((exc) => { log.textContent = String(exc); });
</script>
</body>
</html>
"""


class Bridge:
    def __init__(self, url: str, width: int = 0, height: int = 0,
                 fps: int = 0):
        self.url = url
        self.width = width
        self.height = height
        self.fps = fps
        self.width = width or 1280
        self.height = height or 720
        self.pc: RTCPeerConnection | None = None
        self.player: MediaPlayer | None = None

    async def close(self) -> None:
        if self.pc is not None:
            await self.pc.close()
            self.pc = None
        self.player = None

    def media_options(self) -> dict:
        return {
            "fflags": "nobuffer+discardcorrupt",
            "flags": "low_delay",
            "probesize": "32768",
            "analyzeduration": "0",
            "rtsp_transport": "tcp",
        }

    async def offer(self, payload: dict) -> dict:
        url = str(payload.get("url") or self.url)
        width = int(payload.get("width") or self.width)
        height = int(payload.get("height") or self.height)
        fps = int(payload.get("fps") or self.fps)
        await self.close()
        self.url = url
        self.width = width
        self.height = height
        self.fps = fps
        self.pc = RTCPeerConnection()
        codecs = RTCRtpSender.getCapabilities("video").codecs
        if self.url.startswith("http"):
            video = SnapshotTrack(self.url, self.fps or 4)
        else:
            video = RtspVideoTrack(
                self.url, self.fps or 25, self.width, self.height)
        self.player = video
        self.pc.addTrack(video)
        global H264_CODEC
        if H264_CODEC is None:
            for codec in codecs:
                if codec.mimeType.lower() == "video/h264":
                    H264_CODEC = codec
                    break
        for transceiver in self.pc.getTransceivers():
            if (transceiver.kind == "video" and H264_CODEC is not None
                    and hasattr(transceiver, "setCodecPreferences")):
                transceiver.setCodecPreferences([H264_CODEC])
        offer = RTCSessionDescription(
            sdp=payload["sdp"], type=payload["type"])
        await self.pc.setRemoteDescription(offer)
        answer = await self.pc.createAnswer()
        await self.pc.setLocalDescription(answer)
        return {
            "sdp": self.pc.localDescription.sdp,
            "type": self.pc.localDescription.type,
        }

    async def candidate(self, payload: dict) -> None:
        if self.pc is not None:
            await self.pc.addIceCandidate(payload)


async def index(request: web.Request) -> web.Response:
    return web.Response(text=INDEX, content_type="text/html")


async def handle_offer(request: web.Request) -> web.Response:
    bridge: Bridge = request.app["bridge"]
    payload = await request.json()
    return web.json_response(await bridge.offer(payload))


async def handle_candidate(request: web.Request) -> web.Response:
    bridge: Bridge = request.app["bridge"]
    await bridge.candidate(await request.json())
    return web.json_response({"ok": True})


async def cleanup(app: web.Application) -> None:
    await app["bridge"].close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18190)
    parser.add_argument("--width", type=int, default=0)
    parser.add_argument("--height", type=int, default=0)
    parser.add_argument("--fps", type=int, default=0)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    app = web.Application()
    app["bridge"] = Bridge(args.url, args.width, args.height, args.fps)
    app.router.add_get("/", index)
    app.router.add_post("/offer", handle_offer)
    app.router.add_post("/candidate", handle_candidate)
    app.on_cleanup.append(cleanup)
    print(f"[webrtc] {args.url} -> http://{args.host}:{args.port}/")
    web.run_app(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
