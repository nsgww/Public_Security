"""Smoke 34: F03 calendar, escalation, lane conflict and manual controls."""
from __future__ import annotations

from datetime import datetime
import json
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiServer  # noqa: E402
from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import ScenarioCfg, ZoneCfg, load_site  # noqa: E402
from k3edge.domain import Detection, Frame, ObjClass, Severity, Track  # noqa: E402
from k3edge.perception import BlobDetector  # noqa: E402
from k3edge.platform import TimeAuthority  # noqa: E402
from k3edge.rules.engine import RuleHit  # noqa: E402
from k3edge.rules.scenarios import build_rule  # noqa: E402

SH = ZoneInfo("Asia/Shanghai")


class FakeSource:
    def __init__(self, camera):
        self.camera_id = camera.camera_id

    def open(self):
        return None

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def close(self):
        return None


def person(track_id: int, x: float, y: float, ts: float,
           conf: float = 0.9) -> Track:
    det = Detection(ObjClass.PERSON, conf, x - 0.01, y - 0.04, 0.02, 0.04)
    return Track(track_id, ObjClass.PERSON, det, ts, ts)


def vehicle(track_id: int, x0: float, x1: float, y: float,
            ts: float) -> Track:
    det = Detection(ObjClass.VEHICLE, 0.9, x1 - 0.03, y - 0.05, 0.06, 0.05)
    track = Track(track_id, ObjClass.VEHICLE, det, ts - 0.5, ts)
    track.trail.extend([(ts - 0.5, x0, y), (ts, x1, y)])
    return track


def cfg() -> ScenarioCfg:
    return ScenarioCfg(
        "F03", "cam-test", "f03-test", [
            ZoneCfg("候行区", "polygon",
                    [[0.0, 0.5], [0.2, 0.5], [0.2, 1.0], [0.0, 1.0]],
                    {"category": "waiting"}),
            ZoneCfg("斑马线", "polygon",
                    [[0.35, 0.3], [0.65, 0.3], [0.65, 0.8], [0.35, 0.8]],
                    {"category": "zebra"}),
            ZoneCfg("东侧车道", "polygon",
                    [[0.1, 0.3], [0.55, 0.3], [0.55, 0.8], [0.1, 0.8]],
                    {"category": "vehicle_lane", "lane_id": "east"}),
            ZoneCfg("东侧停止线", "line",
                    [[0.50, 0.3], [0.50, 0.8]],
                    {"category": "stop_line", "lane_id": "east",
                     "direction": "right"}),
            ZoneCfg("东侧冲突区", "polygon",
                    [[0.52, 0.35], [0.65, 0.35], [0.65, 0.75], [0.52, 0.75]],
                    {"category": "conflict", "lane_id": "east"}),
        ],
        {
            "junction_id": "jct-school", "approach_id": "ped",
            "req_n": 1, "req_s": 2, "esc_n": 5, "esc_s": 3,
            "calendar": {
                "timezone": "Asia/Shanghai",
                "workdays": [1, 2, 3, 4, 5],
                "holidays": ["2026-12-08"],
                "temporary_school_days": ["2026-12-12"],
                "periods": [
                    {"name": "school", "start": "07:00", "end": "18:00",
                     "crossing": True},
                    {"name": "dismissal", "start": "16:30", "end": "18:00",
                     "crossing": True, "warning": True},
                ],
            },
        },
    )


def test_rule() -> None:
    rule = build_rule(cfg())
    base = datetime(2026, 12, 7, 16, 40, tzinfo=SH).timestamp()
    hits = rule.update(base, [])
    assert any(hit.kind == "warning_on" for hit in hits), hits

    end = datetime(2026, 12, 7, 18, 1, tzinfo=SH).timestamp()
    assert any(hit.kind == "warning_off" for hit in rule.update(end, []))

    holiday = build_rule(cfg())
    holiday_ts = datetime(2026, 12, 8, 16, 40, tzinfo=SH).timestamp()
    assert not any(hit.kind == "warning_on"
                   for hit in holiday.update(holiday_ts, []))

    temporary = build_rule(cfg())
    temp_ts = datetime(2026, 12, 12, 16, 40, tzinfo=SH).timestamp()
    assert any(hit.kind == "warning_on"
               for hit in temporary.update(temp_ts, []))

    demand_rule = build_rule(cfg())
    morning = datetime(2026, 12, 7, 10, 0, tzinfo=SH).timestamp()
    one = [person(1, 0.1, 0.7, morning)]
    assert not any(hit.kind == "demand_on"
                   for hit in demand_rule.update(morning, one))
    on = demand_rule.update(morning + 2.1, one)
    assert any(hit.kind == "demand_on"
               and hit.payload["level"] == "normal" for hit in on), on

    crowd = [person(index, 0.03 * index, 0.7, morning + 10)
             for index in range(1, 6)]
    demand_rule.update(morning + 10, crowd)
    escalated = demand_rule.update(morning + 13.1, crowd)
    assert any(hit.kind == "demand_escalate"
               and hit.payload["level"] == "escalated"
               for hit in escalated), escalated

    occupancy_rule = build_rule(cfg())
    occupancy_rule.update(morning, [person(1, 0.1, 0.7, morning)])
    crossed = occupancy_rule.update(
        morning + 1, [person(1, 0.58, 0.5, morning + 1)])
    assert any(hit.kind == "occupancy"
               and hit.payload["entering"] == 1
               and hit.payload["group_id"] == "crossing-1"
               for hit in crossed), crossed
    assert any(hit.kind == "pedestrian_state"
               and hit.payload["state"] == "crossing"
               and hit.payload["change"] == "enter" for hit in crossed)
    continuous = occupancy_rule.update(
        morning + 1.5,
        [person(1, 0.58, 0.5, morning + 1.5),
         person(2, 0.55, 0.55, morning + 1.5)])
    assert any(hit.kind == "occupancy"
               and hit.payload["count"] == 2
               and hit.payload["group_id"] == "crossing-1"
               for hit in continuous), continuous
    left = occupancy_rule.update(morning + 2, [])
    assert any(hit.kind == "pedestrian_state"
               and hit.payload["state"] == "crossing"
               and hit.payload["change"] == "leave" for hit in left), left
    next_group = occupancy_rule.update(
        morning + 3, [person(3, 0.55, 0.55, morning + 3)])
    assert any(hit.kind == "occupancy"
               and hit.payload["group_id"] == "crossing-2"
               for hit in next_group), next_group

    conflict_rule = build_rule(cfg())
    conflict_rule.update(
        morning + 20, [person(1, 0.58, 0.5, morning + 20)])
    warned = conflict_rule.update(
        morning + 21, [person(1, 0.58, 0.5, morning + 21),
                       vehicle(7, 0.45, 0.53, 0.55, morning + 21)])
    events = [hit for hit in warned if hit.kind == "event_new"]
    assert len(events) == 1, warned
    assert events[0].payload["lane_id"] == "east"
    assert events[0].payload["timeline"]

    # 事件按“过街批次 + 车辆”去重；新批次可复报，同一批次多辆车分别记录。
    group_rule = build_rule(cfg())
    group_rule.update(
        morning + 30, [person(1, 0.58, 0.5, morning + 30)])
    first_group = group_rule.update(
        morning + 31, [person(1, 0.58, 0.5, morning + 31),
                       vehicle(7, 0.45, 0.53, 0.55, morning + 31)])
    first_events = [hit for hit in first_group if hit.kind == "event_new"]
    assert len(first_events) == 1
    assert first_events[0].payload["group_id"] == "crossing-1"
    group_rule.update(morning + 32, [])
    next_group = group_rule.update(
        morning + 33, [person(2, 0.58, 0.5, morning + 33),
                       vehicle(7, 0.45, 0.53, 0.55, morning + 33),
                       vehicle(8, 0.45, 0.54, 0.57, morning + 33)])
    next_events = [hit for hit in next_group if hit.kind == "event_new"]
    assert {hit.payload["track_id"] for hit in next_events} == {7, 8}
    assert {hit.payload["group_id"] for hit in next_events} == {"crossing-2"}

    far_rule = build_rule(cfg())
    far_rule.update(
        morning + 20, [person(1, 0.42, 0.5, morning + 20)])
    no_event = far_rule.update(
        morning + 21, [person(1, 0.42, 0.5, morning + 21),
                       vehicle(8, 0.45, 0.53, 0.55, morning + 21)])
    assert not [hit for hit in no_event if hit.kind == "event_new"], no_event

    takeover = build_rule(cfg())
    takeover.set_manual_takeover(True, "值守员")
    takeover.update(morning + 20, [person(1, 0.58, 0.5, morning + 20)])
    uncertain = takeover.update(
        morning + 21, [person(1, 0.58, 0.5, morning + 21),
                       vehicle(9, 0.45, 0.53, 0.55, morning + 21)])
    event = next(hit for hit in uncertain if hit.kind == "event_new")
    assert event.payload["uncertain"] is True
    assert "manual_takeover" in event.payload["review_reasons"]


def request(url: str, method: str = "GET", body=None,
            headers: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request_headers = {"Content-Type": "application/json"}
    request_headers.update(headers or {})
    req = urllib.request.Request(
        url, data=data, method=method,
        headers=request_headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        result = json.loads(error.read().decode())
        result["_http_status"] = error.code
        return result


def test_api() -> None:
    with tempfile.TemporaryDirectory(prefix="k3t34_") as tmp:
        config_source = (
            ROOT / "config" / "site.yaml"
            if ROOT.name == "F03_Public_Security"
            else ROOT / "F03_Public_Security" / "config" / "site.yaml"
        )
        config = Path(tmp) / "site.yaml"
        shutil.copyfile(config_source, config)
        site = load_site(str(config), apply_overrides=False)
        app = EdgeApp(
            site, data_dir=tmp, config_path=str(config),
            detector=BlobDetector(),
            source_factory=lambda camera: FakeSource(camera),
            time_authority=TimeAuthority(probe=lambda: {
                "source": "test-ntp", "sync_status": "synchronized",
                "synchronized": True, "offset_ms": 0.0,
            }))
        server = ApiServer(app.api_context(str(config)),
                           host="127.0.0.1", port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        try:
            read_headers = {"X-Token": "demo-duty-token"}
            write_headers = {"X-Token": "demo-admin-token"}
            status = request(f"{base}/api/f03/status?camera_id=cam-f03")
            assert status["ok"] and "calendar" in status["data"]
            defaults = request(
                f"{base}/api/f03/thresholds?camera_id=cam-f03",
                headers=read_headers)
            assert defaults["ok"]
            assert defaults["data"]["thresholds"] == {
                "req_n": 1, "req_s": 2.0, "esc_n": 5, "esc_s": 3.0}
            updated = request(
                f"{base}/api/f03/thresholds?camera_id=cam-f03",
                "PUT", {"req_n": 2, "req_s": 1.5, "esc_n": 6, "esc_s": 4},
                headers=write_headers)
            assert updated["ok"], updated
            assert updated["data"]["thresholds"] == {
                "req_n": 2, "req_s": 1.5, "esc_n": 6, "esc_s": 4.0}
            assert app._f03_rule("cam-f03")[2].req_n == 2
            persisted = load_site(str(config))
            persisted_params = next(
                scenario.params for scenario in persisted.scenarios
                if scenario.camera_id == "cam-f03" and scenario.scenario == "F03")
            assert persisted_params["req_n"] == 2
            invalid_thresholds = request(
                f"{base}/api/f03/thresholds?camera_id=cam-f03",
                "PUT", {"req_n": 7, "esc_n": 6}, headers=write_headers)
            assert invalid_thresholds["_http_status"] == 400
            assert app._f03_rule("cam-f03")[2].req_n == 2

            manual = request(
                f"{base}/api/f03/manual-crossing", "POST",
                {"action": "request", "operator": "值守员", "ttl_s": 10})
            assert manual["ok"]
            assert manual["data"]["receipt"]["status"] == "accepted"
            assert manual["data"]["request"]["request_id"] == \
                manual["data"]["request_id"]
            assert {"junction_id", "approach_id", "type", "observed_at",
                    "expires_at", "quality", "config_version"} <= \
                manual["data"]["request"].keys()
            assert app.gate.requests()[-1].quality["manual"] is True

            takeover = request(
                f"{base}/api/f03/takeover", "POST",
                {"active": True, "operator": "值守员"})
            assert takeover["ok"]
            assert takeover["data"]["manual_takeover"] is True
            bad_ttl = request(
                f"{base}/api/f03/manual-crossing", "POST",
                {"action": "request", "operator": "值守员", "ttl_s": 121})
            assert bad_ttl["_http_status"] == 400
            bad_takeover = request(
                f"{base}/api/f03/takeover", "POST",
                {"active": "false", "operator": "值守员"})
            assert bad_takeover["_http_status"] == 400
            bad_body = request(
                f"{base}/api/f03/takeover", "POST", ["not", "an", "object"])
            assert bad_body["_http_status"] == 400

            camera, scenario, rule = app._f03_rule("cam-f03")
            pipe = app._pipes[0]
            warning_hit = RuleHit(
                "warning_on", morning_ts(), Severity.INFO,
                {"junction_id": "jct-school",
                 "approach_id": "school_warning",
                 "req_type": "school_warning", "ttl_ms": 60000,
                 "periods": ["dismissal"]})
            app._handle_hit(pipe, scenario, rule, warning_hit, None)
            assert app.gate.readback("jct-school")["warning_mode"] == "active"
            warning_off = RuleHit(
                "warning_off", morning_ts() + 1, Severity.INFO,
                {"junction_id": "jct-school",
                 "approach_id": "school_warning"})
            app._handle_hit(pipe, scenario, rule, warning_off, None)
            assert app.gate.readback("jct-school")["warning_mode"] == "off"

            app.manager._clip_recorder = None
            app.manager._vlm_reviewer = None
            image = np.zeros((360, 640, 3), dtype=np.uint8)
            frame = Frame(1, morning_ts(), 1.0, image,
                          camera.camera_id, 640, 360)
            hit = RuleHit("event_new", morning_ts(), Severity.WARN, {
                "key": "F03:test", "track_id": 1, "candidate": True,
                "reason": "ped_on_zebra", "uncertain": False,
                "review_reasons": [], "timeline": list(rule._timeline),
            })
            app._handle_hit(pipe, scenario, rule, hit, frame)
            event = app.store.query(page_size=1)[0][0]
            assert event.detail["phase_known"] is True
            assert event.detail["phase"]
        finally:
            server.stop()
            app.close()


def morning_ts() -> float:
    return datetime(2026, 12, 7, 10, 0, tzinfo=SH).timestamp()


def main() -> None:
    test_rule()
    test_api()
    print("f03 phase1 ok")


if __name__ == "__main__":
    main()
