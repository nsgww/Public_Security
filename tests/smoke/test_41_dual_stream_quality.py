#!/usr/bin/env python3
"""Smoke checks for dual-stream clocking, quality and main-stream recording."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F02_Public_Security", "F03_Public_Security")


class FakeProcess:
    def __init__(self) -> None:
        self.terminated = False

    def poll(self):
        return None if not self.terminated else 0

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self) -> None:
        self.terminated = True


def child(project: str) -> None:
    sys.path.insert(0, str(ROOT / project / "src"))
    from k3edge.events.main_stream import (
        DualStreamClipRecorder, MainStreamRecorder)
    from k3edge.ingestion.quality import VideoQualityMonitor
    from k3edge.ingestion.stream_clock import StreamClockAligner

    clock = StreamClockAligner(
        limit_ms=100, window_size=3, min_samples=1,
        enter_count=1, exit_count=1)
    clock.update("main", 100.0, 10.0)
    normal = clock.update("sub", 100.02, 10.02)
    assert normal["calibrated"] and normal["within_limit"]
    clock.update("main", 101.0, 11.0)
    clock.update("sub", 102.0, 11.0)
    clock.update("main", 103.0, 12.0)
    exceeded = clock.update("sub", 104.0, 12.0)
    assert not exceeded["within_limit"] and abs(exceeded["offset_ms"]) > 100
    clock.update("main", 105.0, 15.0)
    recovered = clock.update("sub", 105.01, 15.01)
    assert recovered["within_limit"]

    over = VideoQualityMonitor(enter_frames=1, exit_frames=1)
    assert over.update(np.full((32, 32, 3), 255, np.uint8))[
        "overexposed"]["state"]
    under = VideoQualityMonitor(enter_frames=1, exit_frames=1)
    assert under.update(np.zeros((32, 32, 3), np.uint8))[
        "underexposed"]["state"]
    frozen = VideoQualityMonitor(enter_frames=1, exit_frames=1)
    textured = np.indices((32, 32)).sum(axis=0).astype(np.uint8) * 7
    rgb = np.repeat(textured[..., None], 3, axis=2)
    assert not frozen.update(rgb)["frozen"]["state"]
    assert frozen.update(rgb.copy())["frozen"]["state"]

    with tempfile.TemporaryDirectory() as tmp:
        class BasicFallback:
            def __init__(self):
                self.calls = []
                self.closed = False

            def submit(self, camera_id, event_id, tag, fps,
                       trigger_ts=None, done_cb=None):
                self.calls.append((
                    camera_id, event_id, tag, fps, trigger_ts, done_cb))
                return True

            def close(self):
                self.closed = True

        fallback = BasicFallback()
        dual = DualStreamClipRecorder(
            str(Path(tmp) / "evidence"), fallback=fallback,
            pre_s=0, post_s=0)
        assert dual.submit(
            "cam-fallback", "event-1", "new", 10.0,
            trigger_ts=123.0, source_uri="rtsp://camera/sub")
        assert fallback.calls == [
            ("cam-fallback", "event-1", "new", 10.0, 123.0, None)]
        dual.close()
        assert fallback.closed

        recorder = MainStreamRecorder(
            "rtsp://user:pass@camera/main", tmp, "cam-1",
            segment_s=2, ffmpeg="fake-ffmpeg")
        command = recorder.ffmpeg_command()
        assert command[:4] == [
            "fake-ffmpeg", "-nostdin", "-v", "error"]
        assert ["-c", "copy"] == command[
            command.index("-c"):command.index("-c") + 2]
        assert command[command.index("-segment_time") + 1] == "2"
        first = recorder.directory / "segment-20260101T000000.ts"
        second = recorder.directory / "segment-20260101T000002.ts"
        recorder.add_segment(str(first), 100.0, 102.0, 10)
        recorder.add_segment(str(second), 102.0, 104.0, 20)
        selected = recorder.select_segments(101.5, 102.5)
        assert [Path(item.path).name for item in selected] == [
            first.name, second.name]

        fake = FakeProcess()
        with patch("k3edge.events.main_stream.shutil.which",
                   return_value="fake-ffmpeg"), patch(
                       "k3edge.events.main_stream.subprocess.Popen",
                       return_value=fake) as popen:
            result = recorder.start()
            assert result["ok"]
            popen.assert_called_once()
            assert popen.call_args.args[0] == command
            recorder.close()
            assert fake.terminated


def static_checks() -> None:
    common = (
        "ingestion/stream_clock.py", "ingestion/quality.py",
        "events/main_stream.py", "ingestion/rtsp.py")
    for relative in common:
        payloads = [
            (ROOT / project / "src/k3edge" / relative).read_bytes()
            for project in PROJECTS
        ]
        assert payloads[0] == payloads[1] == payloads[2], relative

    frame_fields = (
        "media_ts: float | None", "arrival_wall_ts: float | None",
        "arrival_mono: float | None", 'stream_role: str = "sub"')
    for project in PROJECTS:
        base = ROOT / project / "src/k3edge"
        app = (base / "app.py").read_text(encoding="utf-8-sig")
        api = (base / "api/server.py").read_text(encoding="utf-8-sig")
        domain = (base / "domain.py").read_text(encoding="utf-8-sig")
        for field in frame_fields:
            assert field in domain, (project, field)
        for token in (
            "DualStreamClipRecorder", "VideoQualityMonitor",
            "StreamClockAligner", '"quality_monitor"', '"stream_clock"',
            "camera_assets_get=self.camera_assets",
            "onvif_discover=self.onvif_discover"):
            assert token in app, (project, token)
        for route in (
            'path == "/api/cameras"',
            'path == "/api/onvif/discover"',
            'path == "/api/onvif/probe"'):
            assert route in api, (project, route)


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child(sys.argv[2])
        return
    static_checks()
    for project in PROJECTS:
        subprocess.run(
            [sys.executable, __file__, "--child", project],
            cwd=ROOT, check=True, timeout=30)
    print("PASS: dual-stream clock/quality/recording in F01-F03")


if __name__ == "__main__":
    main()
