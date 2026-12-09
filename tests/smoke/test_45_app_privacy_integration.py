#!/usr/bin/env python3
"""验证 F01-F03 应用层只向预览和事件缓存传递脱敏帧。"""
from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("F01_Public_Security", "F02_Public_Security", "F03_Public_Security")


def dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted_name(node.value)}.{node.attr}"
    return ""


def source(node: ast.AST) -> str:
    return ast.unparse(node)


def check_app(project: str) -> None:
    path = ROOT / project / "src/k3edge/app.py"
    payload = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(payload, filename=str(path))

    assert "submit_raw" not in payload, project
    assert "set_frame_sink" not in payload, project
    assert "from .events.privacy import protect_privacy" in payload, project

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    recorder = next(
        node for node in calls
        if dotted_name(node.func) == "DualStreamClipRecorder")
    privacy_flag = next(
        keyword.value for keyword in recorder.keywords
        if keyword.arg == "privacy_evidence")
    assert isinstance(privacy_flag, ast.Constant)
    assert privacy_flag.value is True, project

    process = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "process_frame")
    process_calls = [
        node for node in ast.walk(process) if isinstance(node, ast.Call)]

    detect = next(
        node for node in process_calls
        if dotted_name(node.func) == "self.detector.detect")
    assert [source(arg) for arg in detect.args] == ["frame.image"], project

    privacy = next(
        node for node in process_calls
        if dotted_name(node.func) == "protect_privacy")
    assert detect.lineno < privacy.lineno, project
    assert [source(arg) for arg in privacy.args] == [
        "frame.image", "dets"], project
    assert any(
        keyword.arg == "policy" and source(keyword.value) == "'strict'"
        for keyword in privacy.keywords), project

    privacy_assignment = next(
        node for node in ast.walk(process)
        if isinstance(node, ast.Assign) and node.lineno == privacy.lineno)
    target = privacy_assignment.targets[0]
    assert isinstance(target, ast.Tuple), project
    assert [source(item) for item in target.elts] == [
        "privacy_frame", "_"], project

    pushes = [
        node for node in process_calls
        if dotted_name(node.func) == "self.clips.push"]
    assert len(pushes) == 1, project
    assert privacy.lineno < pushes[0].lineno, project
    assert [source(arg) for arg in pushes[0].args] == [
        "camera_id", "frame.ts", "privacy_frame"], project

    annotations = [
        node for node in process_calls
        if dotted_name(node.func) == "annotate_detections"]
    assert len(annotations) == 1, project
    assert source(annotations[0].args[0]) == "privacy_frame", project

    assert 'pipe["_privacy_detections"] = dets' in payload, project
    assert 'pipe["_detections"] = visible_dets' in payload, project
    manager_calls = [
        node for node in calls
        if dotted_name(node.func) == "self.manager.on_hit"]
    event_manager_call = next(
        node for node in manager_calls
        if any(keyword.arg == "detections" for keyword in node.keywords))
    detections = next(
        keyword.value for keyword in event_manager_call.keywords
        if keyword.arg == "detections")
    assert source(detections) == "pipe.get('_privacy_detections')", project


def main() -> None:
    for project in PROJECTS:
        check_app(project)
    print("PASS: app privacy integration in F01-F03")


if __name__ == "__main__":
    main()
