"""Full-site config version lifecycle: draft, validate, publish and rollback."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .loader import ConfigError
from .loader import load_site

_LOCK = threading.RLock()
MAX_VERSIONS = 20
VERSION_RE = re.compile(r"cfg-v(\d{4})$")
_META_FIELDS = {
    "config_version", "_published_at", "_published_by", "_current_version",
}


def version_dir(config_path: str) -> Path:
    return Path(config_path).with_suffix(".versions")


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    handle, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        data = yaml.safe_load(stream)
    if not isinstance(data, dict):
        raise ValueError(f"配置必须是对象: {path}")
    return data


def _validate_file(path: Path) -> dict:
    """Load with source/zone overrides disabled, then with overrides enabled."""
    site = load_site(str(path), apply_overrides=False)
    load_site(str(path))
    return {
        "site_id": site.site_id,
        "config_version": site.config_version,
        "cameras": len(site.cameras),
        "scenarios": len(site.scenarios),
    }


def load_for_hot_reload(path: Path):
    """Validate a candidate file and return its parsed SiteCfg."""
    try:
        return load_site(str(path))
    except ConfigError as exc:
        raise ValueError(str(exc)) from exc


def _new_version_path(root: Path) -> tuple[str, Path]:
    max_no = 0
    for child in root.iterdir():
        match = VERSION_RE.fullmatch(child.name)
        if match and child.is_file():
            max_no = max(max_no, int(match.group(1)))
    no = max_no + 1
    version = f"cfg-v{no:04d}"
    return version, root / f"{version}.yaml"


def _snapshot_versions(root: Path) -> list[dict]:
    rows = []
    for path in root.glob("cfg-v*.yaml"):
        match = VERSION_RE.fullmatch(path.stem)
        if not match:
            continue
        try:
            data = _read_yaml(path)
        except (OSError, ValueError):
            continue
        rows.append({
            "version": path.stem,
            "config_version": str(data.get("config_version", path.stem)),
            "updated_at": str(data.get("_published_at", "")),
            "published_by": str(data.get("_published_by", "")),
            "current": path.stem == data.get("_current_version", ""),
        })
    return rows


def save_draft(config_path: str, actor: str, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("payload 必须是配置对象")
    if payload.get("site_id") != _read_yaml(Path(config_path)).get("site_id"):
        raise ValueError("site_id 不能修改")
    payload.pop("_published_at", None)
    payload.pop("_published_by", None)
    payload.pop("_current_version", None)
    draft_path = Path(config_path).with_suffix(".draft.yaml")
    _atomic_write_text(
        draft_path, yaml.safe_dump(payload, allow_unicode=True,
                                   sort_keys=False, default_flow_style=False))
    summary = _validate_file(draft_path)
    return {
        "draft_path": str(draft_path),
        **summary,
    }


def get_draft(config_path: str) -> dict | None:
    path = Path(config_path).with_suffix(".draft.yaml")
    if not path.exists():
        return None
    return _read_yaml(path)


def get_current_payload(config_path: str) -> dict:
    """Return the complete current YAML payload for UI editing."""
    return _read_yaml(Path(config_path))


def _comparable_payload(data: dict) -> dict:
    return {key: value for key, value in data.items()
            if key not in _META_FIELDS}


def publish(config_path: str, actor: str, payload: dict | None = None) -> dict:
    candidate_path = Path(config_path).with_suffix(".candidate.yaml")
    try:
        with _LOCK:
            source_path = (Path(config_path).with_suffix(".draft.yaml")
                           if payload is None else None)
            if payload is None:
                if not source_path.exists():
                    raise ValueError("draft_not_found")
                data = _read_yaml(source_path)
            else:
                if not isinstance(payload, dict):
                    raise ValueError("payload 必须是配置对象")
                data = dict(payload)
            current = _read_yaml(Path(config_path))
            if data.get("site_id") != current.get("site_id"):
                raise ValueError("site_id 不能修改")
            current_version = str(current.get("_current_version", ""))
            if (current_version
                    and _comparable_payload(data)
                    == _comparable_payload(current)):
                if source_path is not None:
                    source_path.unlink(missing_ok=True)
                return {
                    "version": current_version,
                    "published_at": str(current.get("_published_at", "")),
                    "published_by": str(current.get("_published_by", actor)),
                    "idempotent": True,
                    **_validate_file(Path(config_path)),
                }
            data.pop("_published_at", None)
            data.pop("_published_by", None)
            data.pop("_current_version", None)
            _atomic_write_text(candidate_path, yaml.safe_dump(
                data, allow_unicode=True, sort_keys=False,
                default_flow_style=False))
            _validate_file(candidate_path)
            root = version_dir(config_path)
            root.mkdir(parents=True, exist_ok=True)

            version, target = _new_version_path(root)
            now = datetime.now(timezone.utc).astimezone().isoformat(
                timespec="seconds")
            data["config_version"] = version
            data["_published_at"] = now
            data["_published_by"] = actor
            data["_current_version"] = version
            _atomic_write_text(target, yaml.safe_dump(
                data, allow_unicode=True, sort_keys=False,
                default_flow_style=False))

            versions = _snapshot_versions(root)
            for row in versions:
                if row["version"] != version:
                    vp = root / f"{row['version']}.yaml"
                    if vp.exists():
                        vd = _read_yaml(vp)
                        vd.pop("_current_version", None)
                        _atomic_write_text(vp, yaml.safe_dump(
                            vd, allow_unicode=True, sort_keys=False,
                            default_flow_style=False))
            old_current = root / f"{str(current.get('_current_version', ''))}.yaml"
            if old_current.exists():
                old_data = _read_yaml(old_current)
                old_data.pop("_current_version", None)
                _atomic_write_text(old_current, yaml.safe_dump(
                    old_data, allow_unicode=True, sort_keys=False,
                    default_flow_style=False))

            backup = Path(config_path).with_suffix(".previous.yaml")
            shutil.copyfile(config_path, backup)
            _atomic_write_text(config_path, yaml.safe_dump(
                data, allow_unicode=True, sort_keys=False,
                default_flow_style=False))
            Path(config_path).with_suffix(".draft.yaml").unlink(missing_ok=True)
            _prune_versions(root)
            summary = _validate_file(config_path)
            return {
                "version": version,
                "published_at": now,
                "published_by": actor,
                "backup_path": str(backup),
                **summary,
            }
    finally:
        Path(config_path).with_suffix(".candidate.yaml").unlink(missing_ok=True)


def rollback(config_path: str, actor: str, version: str) -> dict:
    candidate_path = Path(config_path).with_suffix(".candidate.yaml")
    try:
        with _LOCK:
            if not VERSION_RE.fullmatch(str(version)):
                raise ValueError("非法版本号")
            target = version_dir(config_path) / f"{version}.yaml"
            if not target.exists():
                raise ValueError(f"版本不存在: {version}")
            data = _read_yaml(target)
            current = _read_yaml(Path(config_path))
            if data.get("site_id") != current.get("site_id"):
                raise ValueError("site_id 不匹配，禁止回滚")
            if str(current.get("_current_version", "")) == version:
                return {
                    "version": version,
                    "rollback_by": actor,
                    "idempotent": True,
                    **_validate_file(Path(config_path)),
                }
            backup = Path(config_path).with_suffix(".previous.yaml")
            shutil.copyfile(config_path, backup)
            data["config_version"] = version
            data["_published_at"] = datetime.now(
                timezone.utc).astimezone().isoformat(timespec="seconds")
            data["_published_by"] = actor
            data["_current_version"] = version
            _atomic_write_text(candidate_path, yaml.safe_dump(
                data, allow_unicode=True, sort_keys=False, default_flow_style=False))
            _validate_file(candidate_path)
            _atomic_write_text(config_path, yaml.safe_dump(
                data, allow_unicode=True, sort_keys=False, default_flow_style=False))
            versions = _snapshot_versions(version_dir(config_path))
            for row in versions:
                vp = version_dir(config_path) / f"{row['version']}.yaml"
                if not vp.exists():
                    continue
                vd = _read_yaml(vp)
                if vd.get("_current_version") == version:
                    continue
                vd.pop("_current_version", None)
                _atomic_write_text(vp, yaml.safe_dump(
                    vd, allow_unicode=True, sort_keys=False,
                    default_flow_style=False))
            summary = _validate_file(config_path)
        return {
            "version": version,
            "rollback_by": actor,
            "backup_path": str(backup),
            **summary,
        }
    finally:
        candidate_path.unlink(missing_ok=True)


def list_versions(config_path: str) -> dict:
    current = _read_yaml(Path(config_path)).get("_current_version")
    rows = _snapshot_versions(version_dir(config_path))
    for row in rows:
        row["current"] = row["version"] == current
    return {"versions": rows, "current_version": current}


def _prune_versions(root: Path) -> None:
    rows = []
    for path in root.glob("cfg-v*.yaml"):
        match = VERSION_RE.fullmatch(path.stem)
        if match:
            rows.append((int(match.group(1)), path))
    for _, path in sorted(rows)[:-MAX_VERSIONS]:
        path.unlink(missing_ok=True)
