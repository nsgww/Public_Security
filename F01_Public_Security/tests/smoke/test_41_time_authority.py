"""冒烟 41：操作系统时间同步状态与墙钟跳变。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.platform import TimeAuthority  # noqa: E402


def main() -> None:
    state = {"wall": 1_700_000_000.0, "mono": 100.0, "synced": True}

    def probe():
        return {
            "source": "test-ntp",
            "sync_status": "synchronized" if state["synced"] else "unsynchronized",
            "synchronized": state["synced"],
            "offset_ms": 1.25,
        }

    clock = TimeAuthority(
        probe=probe, wall_clock=lambda: state["wall"],
        monotonic=lambda: state["mono"], stable_samples=2)
    assert clock.snapshot()["control_allowed"] is True
    state["wall"] += 1.0
    state["mono"] += 1.0
    assert clock.snapshot()["clock_jump"] is False

    state["wall"] += 4.0
    state["mono"] += 1.0
    jump = clock.snapshot()
    assert jump["status"] == "clock_jump"
    assert jump["wall_mono_delta_ms"] == 3000.0
    assert jump["control_allowed"] is False
    assert jump["alert"] is True and jump["alert_reason"] == "clock_jump"

    for _ in range(2):
        state["wall"] += 1.0
        state["mono"] += 1.0
        recovered = clock.snapshot()
    assert recovered["clock_jump"] is False
    assert recovered["control_allowed"] is True

    state["synced"] = False
    state["wall"] += 11.0
    state["mono"] += 11.0
    unsynced = clock.snapshot()
    assert unsynced["sync_status"] == "unsynchronized"
    assert unsynced["control_allowed"] is False
    assert unsynced["alert_reason"] == "time_unsynchronized"
    clock.close()
    print("time authority ok")


if __name__ == "__main__":
    main()
