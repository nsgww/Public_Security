"""Smoke 40: persistent source/freeze anomalies create one recoverable event."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.app import EdgeApp  # noqa: E402


class FakeManager:
    def __init__(self) -> None:
        self.open = set()
        self.events = []

    def has_open_key(self, key: str) -> bool:
        return key in self.open

    def on_hit(self, hit, *, camera_id, scenario, **kwargs):
        key = hit.payload["key"]
        self.events.append((hit.kind, key, dict(hit.payload)))
        if hit.kind == "event_recover":
            self.open.discard(key)
        else:
            self.open.add(key)
        return SimpleNamespace(event_id=f"event-{len(self.events)}")


class FakeAudit:
    def log(self, *args, **kwargs):
        pass


def main() -> None:
    manager = FakeManager()
    app = EdgeApp.__new__(EdgeApp)
    app.site = SimpleNamespace(scenarios=[SimpleNamespace(
        camera_id="cam1", scenario="F01",
        params={"device_unavailable_s": 5, "device_recovery_s": 2},
    )])
    app.manager = manager
    app.detector = SimpleNamespace(model_version="test-model")
    app.audit = FakeAudit()
    pipe = {"camera": SimpleNamespace(camera_id="cam1", source="rtsp")}

    unavailable = {"state": "reconnecting"}
    app._update_source_anomaly(pipe, unavailable, 10.0, 100.0)
    app._update_source_anomaly(pipe, unavailable, 14.9, 104.9)
    assert not manager.events, "brief outage must not create an event"
    app._update_source_anomaly(pipe, unavailable, 15.1, 105.1)
    app._update_source_anomaly(pipe, unavailable, 25.0, 115.0)
    assert len(manager.events) == 1
    assert manager.events[0][0] == "event_new"
    app._update_source_anomaly(pipe, {"state": "ok"}, 26.0, 116.0)
    assert [event[0] for event in manager.events] == [
        "event_new", "event_recover"]
    assert manager.events[-1][1] == manager.events[0][1]

    # A process restart restores the existing event key; no duplicate "new".
    restart_pipe = {"camera": SimpleNamespace(camera_id="cam1", source="rtsp")}
    key = "DEVICE:cam1:source_unavailable"
    manager.open.add(key)
    app._update_source_anomaly(restart_pipe, unavailable, 30.0, 120.0)
    app._update_source_anomaly(restart_pipe, unavailable, 36.0, 126.0)
    assert len(manager.events) == 2
    app._update_source_anomaly(restart_pipe, {"state": "ok"}, 37.0, 127.0)
    assert manager.events[-1][0] == "event_recover"
    assert len(manager.events) == 3

    frozen_pipe = {"camera": SimpleNamespace(camera_id="cam1", source="rtsp")}
    app._update_freeze_anomaly(frozen_pipe, True, 40.0, 130.0)
    app._update_freeze_anomaly(frozen_pipe, True, 45.0, 135.0)
    assert manager.events[-1][0] == "event_new"
    assert len(manager.events) == 4
    app._update_freeze_anomaly(frozen_pipe, False, 46.0, 136.0)
    app._update_freeze_anomaly(frozen_pipe, False, 47.9, 137.9)
    assert len(manager.events) == 4, "freeze needs stable recovery delay"
    app._update_freeze_anomaly(frozen_pipe, False, 48.1, 138.1)
    assert manager.events[-1][0] == "event_recover"
    assert len(manager.events) == 5
    print("device anomaly ok")


if __name__ == "__main__":
    main()
