"""Smoke 45: standalone frontend API docs cover current capabilities."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]

DOCS = {
    "F01": ROOT / "F01_Public_Security" / "docs" / "F01接口说明.md",
    "F02": ROOT / "F02_Public_Security" / "docs" / "F02接口说明.md",
    "F03": ROOT / "F03_Public_Security" / "docs" / "F03接口说明.md",
    "F04": ROOT / "F04_Public_Security" / "docs" / "F04前端接口说明.md",
}

COMMON_MARKERS = (
    "/api/health",
    "/api/preview/stream",
    "overlay=1",
    "/api/zones",
    "/api/sources",
    '"source": "none"',
    "/api/sources/upload",
    "/api/models",
    "/api/events",
    "/api/stream",
    "status_version",
    "E_BAD_MODEL",
)

SCENARIO_MARKERS = {
    "F01": (
        "/api/thresholds",
        "/api/events/{event_id}/snapshot",
        "density_per_m2",
        "low_confidence",
        "device_anomalies",
    ),
    "F02": (
        "/api/events/{event_id}/evidence",
        "/api/events/{event_id}/export",
        "review_required",
        "segment_id",
        "truncated",
    ),
    "F03": (
        "/api/f03/status",
        "/api/f03/thresholds",
        "/api/f03/manual-crossing",
        "/api/f03/takeover",
        "manual_takeover",
        "review_reasons",
    ),
    "F04": (
        "/api/signal/readback",
        "confirm_s",
        "clear_s",
        "signal.mode",
    ),
}


def main() -> None:
    for scenario, path in DOCS.items():
        assert path.is_file(), f"missing {scenario} API doc"
        text = path.read_text(encoding="utf-8")
        assert text.startswith(f"# {scenario} "), f"{scenario} title drift"
        for marker in COMMON_MARKERS:
            assert marker in text, f"{scenario} doc missing {marker}"
        for marker in SCENARIO_MARKERS[scenario]:
            assert marker in text, f"{scenario} doc missing {marker}"
        readme = path.parents[1] / "README.md"
        assert path.name in readme.read_text(encoding="utf-8"), (
            f"{scenario} README missing API doc link")

    f04 = DOCS["F04"].read_text(encoding="utf-8")
    for unsupported in (
        "/api/f03/status",
        "/api/f03/thresholds",
        "/api/f03/manual-crossing",
        "/api/f03/takeover",
        "/api/thresholds",
    ):
        assert unsupported not in f04, f"F04 doc lists unsupported {unsupported}"

    print("frontend api docs ok")


if __name__ == "__main__":
    main()
