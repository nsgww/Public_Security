#!/usr/bin/env python3
"""OpenStore contract smoke checks for health, config lifecycle and F03 calendar."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]


def _health_module(project: str):
    path = ROOT / project / "src/k3edge/platform/health.py"
    spec = importlib.util.spec_from_file_location(
        f"{project}_health", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def check_health() -> None:
    for project in (
            "F01_Public_Security", "F02_Public_Security",
            "F03_Public_Security"):
        monitor = _health_module(project).HealthMonitor(
            tempfile.gettempdir())
        monitor.update_source({"camera_id": "online", "state": "ok"})
        monitor.update_source({
            "camera_id": "retry", "state": "reconnecting"})
        snapshot = monitor.snapshot({}, {})
        assert snapshot["cameras"] == {
            "total": 2, "online": 1, "offline": 0, "reconnecting": 1,
        }
        assert set(snapshot["disk"]) == {
            "used_percent", "free_bytes", "total_bytes", "path",
        }
        assert snapshot["cameras"]["total"] == len(snapshot["sources"])


def check_config_lifecycle() -> None:
    sys.path.insert(0, str(ROOT / "F03_Public_Security/src"))
    from k3edge.api.server import _config_ui_enabled
    from k3edge.config.versions import (
        get_current_payload, list_versions, publish, rollback, save_draft)

    previous = os.environ.pop("K3_CONFIG_UI_ENABLED", None)
    try:
        assert _config_ui_enabled()
        os.environ["K3_CONFIG_UI_ENABLED"] = "0"
        assert not _config_ui_enabled()
    finally:
        if previous is None:
            os.environ.pop("K3_CONFIG_UI_ENABLED", None)
        else:
            os.environ["K3_CONFIG_UI_ENABLED"] = previous

    with tempfile.TemporaryDirectory() as tmp:
        config_path = Path(tmp) / "site.yaml"
        shutil.copyfile(
            ROOT / "F03_Public_Security/config/site.yaml", config_path)
        payload = get_current_payload(str(config_path))
        save_draft(str(config_path), "config", payload)
        first = publish(str(config_path), "config")
        repeated = publish(str(config_path), "config", payload)
        assert repeated["version"] == first["version"]
        assert repeated["idempotent"] is True
        same_rollback = rollback(
            str(config_path), "config", first["version"])
        assert same_rollback["idempotent"] is True

        thresholds_path = config_path.with_suffix(".thresholds.json")
        first_sidecar = {
            "site_id": payload["site_id"],
            "scenarios": {},
            "marker": "first",
        }
        thresholds_path.write_text(
            json.dumps(first_sidecar), encoding="utf-8")
        save_draft(str(config_path), "config", payload)
        bundled_first = publish(str(config_path), "config")
        second_sidecar = dict(first_sidecar, marker="second")
        thresholds_path.write_text(
            json.dumps(second_sidecar), encoding="utf-8")
        save_draft(str(config_path), "config", payload)
        bundled_second = publish(str(config_path), "config")
        assert bundled_second["version"] != bundled_first["version"]
        rows = list_versions(str(config_path))["versions"]
        assert all(row["bundled"] for row in rows[-2:])
        restored = rollback(
            str(config_path), "config", bundled_first["version"])
        assert restored.get("idempotent") is not True
        assert json.loads(thresholds_path.read_text(
            encoding="utf-8"))["marker"] == "first"


def check_calendar() -> None:
    from k3edge.config.calendar import normalize_calendar
    from k3edge.config.models import ScenarioCfg
    from k3edge.rules.scenarios.f03_school import F03SchoolRule

    calendar = normalize_calendar({
        "workdays": [1, 2, 3, 4, 5],
        "holidays": ["2026-12-08"],
        "temporary_school_days": [],
        "periods": [{
            "name": "normal", "start": "07:00", "end": "18:00",
            "crossing": True, "warning": False,
        }],
        "date_overrides": [{
            "date": "2026-12-08", "school_day": True,
            "periods": [{
                "name": "late", "start": "19:00", "end": "20:00",
                "crossing": True, "warning": True,
            }],
        }],
    })
    rule = F03SchoolRule(ScenarioCfg(
        "F03", "cam-f03", "test", [], {"calendar": calendar}))
    ts = datetime(
        2026, 12, 8, 19, 30,
        tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    state = rule._calendar_state(ts)
    assert state["active"] is True
    assert state["warning"] is True
    assert state["periods"] == ["late"]
    rule._wait_since = ts
    rule._escalate_since = ts
    rule.update_calendar(calendar)
    assert rule._wait_since is None
    assert rule._escalate_since is None


def check_http_contract() -> None:
    from k3edge.api.server import ApiServer
    from k3edge.app import EdgeApp
    from k3edge.config.loader import load_site
    from k3edge.ingestion.disconnected import DisconnectedSource

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config_path = root / "site.yaml"
        shutil.copyfile(
            ROOT / "F03_Public_Security/config/site.yaml", config_path)
        site = load_site(str(config_path))
        app = EdgeApp(
            site, data_dir=str(root / "data"), config_path=str(config_path),
            source_factory=lambda camera: DisconnectedSource(
                camera.camera_id, width=camera.width,
                height=camera.height, fps=camera.fps))
        server = ApiServer(
            app.api_context(str(config_path)), host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"

        def request(path: str, method: str = "GET", payload=None,
                    expected_status: int = 200):
            body = (None if payload is None else
                    json.dumps(payload).encode("utf-8"))
            req = urllib.request.Request(
                base + path, data=body, method=method,
                headers={"X-Token": "demo-config-token",
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as response:
                assert response.status == expected_status
                return json.load(response)["data"]

        try:
            versions = request("/api/config/versions")
            assert versions["versions"] == []
            health = request("/api/health")
            assert health["cameras"]["total"] == 1
            assert health["cameras"]["total"] == len(health["sources"])
            calendar = request("/api/f03/calendar?camera_id=cam-f03")
            payload = dict(calendar["calendar"])
            payload["date_overrides"] = [{
                "date": "2027-01-03", "school_day": False,
            }]
            updated = request(
                "/api/f03/calendar?camera_id=cam-f03", "PUT", payload)
            assert updated["calendar"]["date_overrides"][0] == {
                "date": "2027-01-03", "school_day": False,
            }
            templates = request("/api/templates")
            assert {item["scenario"] for item in templates["items"]} == {
                "F01", "F02", "F03"}
            current_zones = [
                zone.zone_id for zone in app.site.scenarios[0].zones]
            applied = request(
                "/api/templates/f03-school-default/apply", "POST",
                {"camera_id": "cam-f03"})
            assert applied["published"] is False
            assert applied["requires_zone_calibration"] is True
            assert [
                zone.zone_id for zone in app.site.scenarios[0].zones
            ] == current_zones
            assert config_path.with_suffix(".draft.yaml").is_file()

            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                video = root / "sample.mp4"
                subprocess.run([
                    ffmpeg, "-y", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=320x240:r=10", "-t", "0.6",
                    "-c:v", "mpeg4", str(video),
                ], check=True, timeout=15)
                events_before = app.store.query(page_size=1)[1]
                requests_before = len(app.gate.requests())
                job = request(
                    "/api/replay/run", "POST", {
                        "camera_id": "cam-f03", "scenario": "F03",
                        "source": {"type": "file", "path": str(video)},
                        "config_ref": "draft", "max_frames": 2,
                    }, expected_status=202)
                deadline = time.monotonic() + 20
                while job["status"] in ("queued", "running"):
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
                    job = request(f"/api/replay/{job['job_id']}")
                assert job["status"] == "completed", job.get("error")
                assert job["result"]["isolated"] is True
                assert app.store.query(page_size=1)[1] == events_before
                assert len(app.gate.requests()) == requests_before
        finally:
            server.stop()
            app.close()


if __name__ == "__main__":
    check_health()
    check_config_lifecycle()
    check_calendar()
    check_http_contract()
    print("PASS: OpenStore contract health/config/calendar")
