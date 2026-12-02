#!/usr/bin/env python3
"""Migrate saved zone ids to Chinese while preserving category and geometry."""
from __future__ import annotations

import json
import sys
from pathlib import Path

DEFAULT_ZH_IDS = {
    "watch": "人员聚集区",
    "exclude": "排除区",
    "watch-1": "人员聚集区",
    "excl-stage": "排除区",
    "zone-3": "第二聚集区",
    "side_a": "起始侧区域",
    "fence_band": "护栏窄带",
    "side_b": "对侧区域",
    "opening-1": "合法开口",
    "opening": "合法开口",
    "waiting": "候行区",
    "zebra": "斑马线",
    "vehicle_lane": "车道观察区",
    "stop_line": "机动车停止线",
    "approach-east": "东侧进口区",
}

CATEGORY_ZH = {
    "watch-1": "watch",
    "excl-stage": "exclude",
    "side_a": "side_a",
    "fence_band": "fence_band",
    "side_b": "side_b",
    "opening-1": "opening",
    "waiting": "waiting",
    "zebra": "zebra",
    "vehicle_lane": "vehicle_lane",
    "stop_line": "stop_line",
    "approach-east": "approach",
}


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: migrate_zone_ids_zh.py CONFIG.zones.json")
        return 2
    path = Path(sys.argv[1])
    data = json.loads(path.read_text(encoding="utf-8"))
    scenarios = data.get("scenarios", {})
    if not isinstance(scenarios, dict):
        raise SystemExit("bad scenarios")

    for item in scenarios.values():
        if not isinstance(item, dict):
            continue
        zones = item.get("zones", [])
        for zone in zones:
            attrs = zone.get("attrs", {})
            category = attrs.get("category")
            old_id = zone.get("zone_id", "")
            if category in CATEGORY_ZH:
                attrs["category"] = CATEGORY_ZH[category]
                category = attrs["category"]
            if attrs.get("opening", False):
                attrs["category"] = "opening"
            if old_id in DEFAULT_ZH_IDS:
                zone["zone_id"] = DEFAULT_ZH_IDS[old_id]
                attrs.setdefault("label", zone["zone_id"])
            zone["attrs"] = attrs

    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"migrated {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
