"""Smoke 43: F01 WebUI exposes zone area_m2 editing."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PAGES = ("F01_Public_Security/src/k3edge/api/web/index.html",)


def main() -> None:
    for page in PAGES:
        path = ROOT / page
        assert path.is_file(), f"missing {page}"
        html = path.read_text(encoding="utf-8")
        for marker in (
            'id="zone-area"',
            'var zoneAreaInput = $("zone-area");',
            "zone.attrs.area_m2 = area",
            "delete zone.attrs.area_m2",
        ):
            assert marker in html, f"{page} missing {marker}"
    print("zone area webui ok")


if __name__ == "__main__":
    main()
