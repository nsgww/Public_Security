"""Smoke 41: F01 open events survive restart and close on threshold change."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.app import EdgeApp  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.domain import EventStage, Severity  # noqa: E402
from k3edge.events import EventManager, EventStore  # noqa: E402
from k3edge.rules.engine import RuleHit  # noqa: E402


class FakeSource:
    def __init__(self, camera):
        self.camera_id = camera.camera_id

    def status(self):
        return {"camera_id": self.camera_id, "state": "ok", "fps": 1.0}

    def open(self):
        return None

    def close(self):
        return None


def hit(kind: str, ts: float, count: int = 7) -> RuleHit:
    return RuleHit(
        kind, ts, Severity.WARN,
        {"key": "F01:watch:监测区1", "zone_id": "监测区1",
         "zone_kind": "watch", "count": count, "peak": count})


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="k3t41_") as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "events.db"
        store = EventStore(str(db_path))
        first = EventManager(store, str(tmp_path / "evidence"), "f01-gathering")
        created = first.on_hit(
            hit("event_new", 100.0), camera_id="cam-f01", scenario="F01",
            rule_version="v1", model_version="m1")
        assert created is not None
        first.store.close()

        reopened_store = EventStore(str(db_path))
        restarted = EventManager(
            reopened_store, str(tmp_path / "evidence"), "f01-gathering")
        escalated = restarted.on_hit(
            hit("event_escalate", 105.0, 9), camera_id="cam-f01",
            scenario="F01", rule_version="v1", model_version="m1")
        assert escalated is not None, "重启后升级命中不应被忽略"
        assert escalated.event_id == created.event_id
        assert escalated.stage is EventStage.ESCALATED
        recovered = restarted.on_hit(
            hit("event_recover", 110.0, 1), camera_id="cam-f01",
            scenario="F01", rule_version="v1", model_version="m1")
        assert recovered is not None and recovered.stage is EventStage.RECOVERED
        reopened_store.close()

        config = tmp_path / "site.yaml"
        source_config = (
            ROOT / "config" / "site.yaml"
            if (ROOT / "config" / "site.yaml").exists()
            else ROOT / "F01_Public_Security" / "config" / "site.yaml")
        shutil.copyfile(source_config, config)
        app = EdgeApp(
            load_site(str(config)), data_dir=str(tmp_path / "app-data"),
            config_path=str(config), source_factory=FakeSource)
        try:
            open_event = app.manager.on_hit(
                hit("event_new", 200.0), camera_id="cam-f01", scenario="F01",
                rule_version="v1", model_version="m1")
            assert open_event is not None
            app.update_f01_thresholds(
                "cam-f01", "F01",
                {"warn_n": 20, "warn_s": 10, "esc_n": 30, "esc_s": 15})
            closed = app.store.get(open_event.event_id)
            assert closed is not None and closed.stage is EventStage.CLOSED
            assert closed.detail.get("close_reason") == "threshold_changed"
            override = json.loads(
                config.with_suffix(".thresholds.json").read_text("utf-8"))
            params = override["scenarios"]["F01:cam-f01"]["params"]
            assert params["warn_n"] == 20 and params["warn_s"] == 10.0
            assert params["esc_n"] == 30 and params["esc_s"] == 15.0

            queue_event = app.manager.on_hit(
                RuleHit("event_new", 210.0, Severity.WARN, {
                    "key": "F01:queue:排队区1",
                    "zone_id": "排队区1",
                    "zone_kind": "queue",
                    "count": 6,
                    "peak": 6,
                }),
                camera_id="cam-f01", scenario="F01",
                rule_version="v1", model_version="m1")
            assert queue_event is not None
            app.update_f01_thresholds(
                "cam-f01", "F01", {"warn_n": 21})
            still_open = app.store.get(queue_event.event_id)
            assert still_open is not None
            assert still_open.stage is not EventStage.CLOSED, (
                "只改监测区时不应关闭排队区事件")

            app.update_zones(
                "cam-f01", "F01",
                [{
                    "zone_id": "监测区1",
                    "kind": "rect",
                    "points": [[0.8, 0.8], [0.95, 0.8],
                               [0.95, 0.95], [0.8, 0.95]],
                    "attrs": {"label": "无人区", "category": "watch"},
                }])
            zone_closed = app.store.get(still_open.event_id)
            assert zone_closed is not None
            assert zone_closed.stage is EventStage.CLOSED
            assert zone_closed.detail.get("close_reason") == "zone_changed"
        finally:
            app.close()
    print("event restart and threshold close ok")


if __name__ == "__main__":
    main()
