#!/usr/bin/env python3
"""Smoke checks for import previews, approvals and scenario copying."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F02_Public_Security",
            "F03_Public_Security")


def _zones(scenario: str) -> list[dict]:
    polygon = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]
    categories = {
        "F01": (("watch", ""),),
        "F02": (("side_a", ""), ("fence_band", ""), ("side_b", "")),
        "F03": (("waiting", ""), ("zebra", ""),
                ("vehicle_lane", "lane-1"), ("stop_line", "lane-1"),
                ("conflict", "lane-1")),
    }[scenario]
    result = []
    for index, (category, lane_id) in enumerate(categories):
        attrs = {"category": category}
        if lane_id:
            attrs["lane_id"] = lane_id
        result.append({
            "zone_id": f"{category}-{index}",
            "kind": "line" if category == "stop_line" else "polygon",
            "points": polygon[:2] if category == "stop_line" else polygon,
            "attrs": attrs,
        })
    return result


def child(project: str) -> None:
    sys.path.insert(0, str(ROOT / project / "src"))
    from k3edge.config.approvals import approve, consume, submit
    from k3edge.config.imports import apply_import, preview_import
    from k3edge.config.templates import copy_scenario_config
    from k3edge.config.versions import get_draft, save_draft

    scenario = project[:3]
    with tempfile.TemporaryDirectory() as temporary:
        config_path = Path(temporary) / "site.yaml"
        payload = {
            "site_id": "smoke", "config_version": "v1",
            "cameras": [
                {
                    "camera_id": "cam-a", "source": "rtsp",
                    "uri": "rtsp://host/inference", "fps": 10,
                    "credential_ref": "current-primary-ref",
                    "inference_stream": {
                        "uri": "rtsp://host/inference", "fps": 10,
                        "width": 640, "height": 360,
                        "credential_ref": "current-inference-ref",
                    },
                    "record_stream": {
                        "uri": "rtsp://host/record", "fps": 10,
                        "width": 640, "height": 360,
                        "credential_ref": "current-record-ref",
                    },
                },
                {"camera_id": "cam-b", "source": "synthetic",
                 "scene": "people", "fps": 10},
            ],
            "scenarios": [
                {"scenario": scenario, "camera_id": camera,
                 "rule_version": "v1", "zones": _zones(scenario),
                 "params": {"threshold": threshold}}
                for camera, threshold in (("cam-a", 1), ("cam-b", 9))
            ],
        }
        config_path.write_text(yaml.safe_dump(
            payload, allow_unicode=True, sort_keys=False), encoding="utf-8")

        invalid = copy.deepcopy(payload)
        invalid["scenarios"][0]["zones"].append(
            copy.deepcopy(invalid["scenarios"][0]["zones"][0]))
        try:
            preview_import(str(config_path), invalid)
            raise AssertionError("duplicate zone binding accepted")
        except ValueError:
            pass

        secret_import = copy.deepcopy(payload)
        secret_camera = secret_import["cameras"][0]
        secret_camera["camera_id"] = "imported-a"
        secret_camera["uri"] = "rtsp://user:secret@host/inference"
        secret_camera["inference_stream"]["uri"] = (
            "rtsp://user:secret@host/inference")
        secret_camera["record_stream"]["uri"] = (
            "rtsp://user:secret@host/record")
        secret_camera.pop("credential_ref")
        secret_camera["inference_stream"].pop("credential_ref")
        secret_camera["record_stream"].pop("credential_ref")
        secret_import["scenarios"][0]["camera_id"] = "imported-a"
        secret_preview = preview_import(
            str(config_path), secret_import,
            {"imported-a": "cam-a", "cam-b": "cam-b"})
        preview_store = config_path.with_suffix(
            ".import-previews.json").read_text(encoding="utf-8")
        returned_diff = json.dumps(
            secret_preview["diff"], ensure_ascii=False)
        for exposed in ("user:secret@", "user@", "secret"):
            assert exposed not in preview_store
            assert exposed not in returned_diff
        stored = json.loads(preview_store)["previews"][
            secret_preview["preview_id"]]["payload"]["cameras"][0]
        assert stored["uri"] == "rtsp://host/inference"
        assert stored["credential_ref"] == "current-primary-ref"
        assert (stored["inference_stream"]["credential_ref"]
                == "current-inference-ref")
        assert (stored["record_stream"]["credential_ref"]
                == "current-record-ref")

        imported = copy.deepcopy(payload)
        imported["scenarios"][0]["params"]["threshold"] = 2
        preview = preview_import(str(config_path), imported)
        assert len(preview["preview_id"]) == 64
        assert not config_path.with_suffix(".draft.yaml").exists()
        assert preview["diff"]["scenarios"]
        try:
            apply_import(str(config_path), "operator", "0" * 64)
            raise AssertionError("unbound preview applied")
        except ValueError:
            pass
        apply_import(str(config_path), "operator", preview["preview_id"])
        assert get_draft(str(config_path))["scenarios"][0]["params"][
            "threshold"] == 2

        request = submit(str(config_path), "alice")
        for actor, role in (("alice", "admin"), ("bob", "operator")):
            try:
                approve(str(config_path), request["approval_id"], actor, role)
                raise AssertionError("approval separation bypassed")
            except PermissionError:
                pass
        approve(str(config_path), request["approval_id"], "bob", "admin")
        changed = get_draft(str(config_path))
        changed["scenarios"][0]["params"]["threshold"] = 3
        save_draft(str(config_path), "alice", changed)
        try:
            consume(str(config_path), request["approval_id"], "publisher")
            raise AssertionError("changed draft consumed")
        except ValueError:
            pass
        request = submit(str(config_path), "alice")
        approve(str(config_path), request["approval_id"], "bob", "admin")
        consumed = consume(
            str(config_path), request["approval_id"], "publisher")
        assert consumed["status"] == "consumed"
        try:
            consume(str(config_path), request["approval_id"], "publisher")
            raise AssertionError("approval consumed twice")
        except ValueError:
            pass

        result = copy_scenario_config(
            str(config_path), "operator", scenario, "cam-a", "cam-b")
        assert result["requires_zone_calibration"]
        draft = get_draft(str(config_path))
        source, target = draft["scenarios"]
        assert target["camera_id"] == "cam-b"
        assert target["zones"] == source["zones"]
        assert target["params"]["threshold"] == source["params"]["threshold"]


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        child(sys.argv[2])
        return
    for project in PROJECTS:
        subprocess.run(
            [sys.executable, __file__, "--child", project],
            cwd=ROOT, check=True, timeout=30)
    print("PASS: config import/approval/copy in F01-F03")


if __name__ == "__main__":
    main()
