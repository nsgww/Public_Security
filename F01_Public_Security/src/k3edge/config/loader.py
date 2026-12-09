"""配置加载与校验。

边界：加载即校验，非法配置直接拒绝（对应需求"校验失败禁止发布"的 Demo 形态）。
校验项：必填字段、坐标范围、多边形点数、场景/摄像机绑定、门限为正。
"""
from __future__ import annotations

import yaml

from .models import CameraCfg, ScenarioCfg, SiteCfg, ZoneCfg
from .cameras import validate_asset
from .credentials import migrate_legacy_source
from .model_overrides import apply_model_overrides, load_model_overrides
from .sources import apply_source_overrides, load_source_overrides, normalize_source
from .thresholds import apply_threshold_overrides, load_threshold_overrides
from .zones import apply_zone_overrides, load_zone_overrides

KNOWN_SCENARIOS = {"F01", "F02", "F03", "F04"}
KNOWN_SOURCES = {"synthetic", "file", "rtsp", "none"}
KNOWN_ZONE_KINDS = {"polygon", "rect", "line", "band"}


class ConfigError(Exception):
    """配置非法。message 汇总全部问题，便于一次性修。"""


def _check(cond: bool, errors: list[str], msg: str) -> None:
    if not cond:
        errors.append(msg)


def _parse_zone(raw: dict, errors: list[str], ctx: str) -> ZoneCfg | None:
    zid = raw.get("zone_id", "")
    kind = raw.get("kind", "polygon")
    points = raw.get("points", [])
    _check(bool(zid), errors, f"{ctx}: zone_id 缺失")
    _check(kind in KNOWN_ZONE_KINDS, errors, f"{ctx}.{zid}: 未知 kind={kind}")
    min_pts = 2 if kind == "line" else 4 if kind == "rect" else 3
    _check(len(points) >= min_pts, errors, f"{ctx}.{zid}: 点数 {len(points)} < {min_pts}")
    for i, p in enumerate(points):
        ok = (isinstance(p, (list, tuple)) and len(p) == 2
              and all(isinstance(v, (int, float)) and 0.0 <= v <= 1.0 for v in p))
        _check(ok, errors, f"{ctx}.{zid}: 第{i}个坐标非法(须为[0,1]归一化)")
    if errors:
        return None
    return ZoneCfg(zone_id=zid, kind=kind, points=[list(map(float, p)) for p in points],
                   attrs=dict(raw.get("attrs", {})))


def load_site(path: str, apply_overrides: bool = True) -> SiteCfg:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: 顶层必须是 mapping")
    try:
        for camera in raw.get("cameras", []) or []:
            if isinstance(camera, dict):
                migrate_legacy_source(
                    path, str(camera.get("camera_id", "")), camera)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    if apply_overrides:
        try:
            apply_source_overrides(raw, load_source_overrides(path))
            apply_zone_overrides(raw, load_zone_overrides(path))
            apply_model_overrides(raw, load_model_overrides(path))
            apply_threshold_overrides(raw, load_threshold_overrides(path))
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

    errors: list[str] = []
    site_id = raw.get("site_id", "")
    _check(bool(site_id), errors, "site_id 缺失")
    config_version = str(raw.get("config_version", "v1"))

    cameras: list[CameraCfg] = []
    for i, c in enumerate(raw.get("cameras", []) or []):
        ctx = f"cameras[{i}]"
        cid = c.get("camera_id", "")
        src = c.get("source", "")
        _check(bool(cid), errors, f"{ctx}: camera_id 缺失")
        _check(src in KNOWN_SOURCES, errors, f"{ctx}: 未知 source={src}")
        if src == "synthetic":
            _check(bool(c.get("scene")), errors, f"{ctx}: synthetic 需要 scene")
        clean = dict(c)
        if src in ("file", "rtsp", "none"):
            try:
                clean = {**c, **normalize_source(c)}
            except (TypeError, ValueError) as exc:
                errors.append(f"{ctx}: {exc}")
        if src in ("file", "rtsp"):
            _check(bool(clean.get("uri")), errors, f"{ctx}: source={src} 需要 uri")
        try:
            asset = validate_asset(dict(clean.get("asset", {}) or {}))
        except (TypeError, ValueError) as exc:
            errors.append(f"{ctx}: {exc}")
            asset = {}
        _check(int(clean.get("fps", 10)) > 0, errors, f"{ctx}: fps 必须为正")
        cameras.append(CameraCfg(
            camera_id=cid, source=src, uri=clean.get("uri", ""),
            width=int(clean.get("width", 640)),
            height=int(clean.get("height", 360)),
            fps=int(clean.get("fps", 10)), scene=clean.get("scene", ""),
            device_id=str(clean.get("device_id", "")),
            inference_stream=dict(clean.get("inference_stream", {}) or {}),
            record_stream=dict(clean.get("record_stream", {}) or {}),
            credential_ref=str(clean.get("credential_ref", "")),
            asset=asset,
        ))
    cam_ids = {c.camera_id for c in cameras}
    _check(len(cam_ids) == len(cameras), errors, "camera_id 重复")

    scenarios: list[ScenarioCfg] = []
    for i, s in enumerate(raw.get("scenarios", []) or []):
        ctx = f"scenarios[{i}]"
        name = s.get("scenario", "")
        _check(name in KNOWN_SCENARIOS, errors, f"{ctx}: 未知场景={name}")
        cid = s.get("camera_id", "")
        _check(cid in cam_ids, errors, f"{ctx}: 绑定的摄像机不存在={cid}")
        _check(bool(s.get("rule_version")), errors, f"{ctx}: rule_version 缺失")
        zones: list[ZoneCfg] = []
        for j, z in enumerate(s.get("zones", []) or []):
            zc = _parse_zone(z, errors, f"{ctx}.zones[{j}]")
            if zc:
                zones.append(zc)
        zids = [z.zone_id for z in zones]
        _check(len(set(zids)) == len(zids), errors, f"{ctx}: zone_id 重复")
        params = dict(s.get("params", {}) or {})
        for k, v in params.items():
            if isinstance(v, (int, float)) and not k.endswith("_id"):
                _check(v >= 0, errors, f"{ctx}: 参数 {k} 不能为负")
        scenarios.append(ScenarioCfg(
            scenario=name, camera_id=cid, rule_version=str(s.get("rule_version", "")),
            zones=zones, params=params,
        ))

    if errors:
        raise ConfigError("配置校验失败:\n  - " + "\n  - ".join(errors))

    return SiteCfg(
        site_id=site_id,
        config_version=config_version,
        cameras=cameras,
        scenarios=scenarios,
        models=dict(raw.get("models", {}) or {}),
        signal=dict(raw.get("signal", {}) or {}),
        notify=dict(raw.get("notify", {}) or {}),
        evidence=dict(raw.get("evidence", {}) or {}),
        tokens=dict(raw.get("tokens", {}) or {}),
    )
