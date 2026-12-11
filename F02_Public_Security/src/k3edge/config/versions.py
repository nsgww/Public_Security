"""Full-site config version lifecycle: draft, validate, publish and rollback."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from contextlib import contextmanager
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
_SIDECAR_SUFFIXES = (
    ".zones.json", ".sources.json", ".thresholds.json", ".models.json",
    ".cameras.json",
)


def version_dir(config_path: str) -> Path:
    return Path(config_path).with_suffix(".versions")


@contextmanager
def config_transaction():
    """Serialize a filesystem mutation with its runtime reload."""
    with _LOCK:
        yield


def snapshot_config_state(config_path: str) -> dict:
    """Capture all publish/rollback managed files for transaction recovery."""
    config = Path(config_path)
    draft = config.with_suffix(".draft.yaml")
    paths = [
        config, config.with_suffix(".previous.yaml"), draft,
        *(_sidecar_path(config, suffix) for suffix in _SIDECAR_SUFFIXES),
        *(_sidecar_path(draft, suffix) for suffix in _SIDECAR_SUFFIXES),
    ]
    root = version_dir(config_path)
    with _LOCK:
        return {
            "files": {
                str(path): path.read_bytes() if path.is_file() else None
                for path in paths
            },
            "version_root_exists": root.is_dir(),
            "versions": {
                str(path.relative_to(root)): path.read_bytes()
                for path in root.rglob("*") if path.is_file()
            } if root.is_dir() else {},
        }


def restore_config_state(config_path: str, snapshot: dict) -> None:
    """Restore a snapshot, including drafts and version current markers."""
    root = version_dir(config_path)
    with _LOCK:
        for name, payload in snapshot["files"].items():
            path = Path(name)
            if payload is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write_bytes(path, payload)
        if root.exists():
            shutil.rmtree(root)
        if snapshot["version_root_exists"]:
            root.mkdir(parents=True, exist_ok=True)
            for name, payload in snapshot["versions"].items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write_bytes(path, payload)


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


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path = Path(path)
    handle, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _sidecar_path(config_path: str | Path, suffix: str) -> Path:
    return Path(config_path).with_suffix(suffix)


def _sidecar_state(config_path: str | Path) -> dict[str, bytes | None]:
    return {
        suffix: (path.read_bytes() if path.is_file() else None)
        for suffix in _SIDECAR_SUFFIXES
        for path in (_sidecar_path(config_path, suffix),)
    }


def _manifest_path(root: Path, version: str) -> Path:
    return root / f"{version}.bundle.json"


def _bundle_sidecar_path(root: Path, version: str, suffix: str) -> Path:
    return root / f"{version}{suffix}"


def _write_sidecar_bundle(root: Path, version: str,
                          state: dict[str, bytes | None]) -> None:
    files = {}
    for suffix, payload in state.items():
        target = _bundle_sidecar_path(root, version, suffix)
        if payload is None:
            target.unlink(missing_ok=True)
            files[suffix] = None
            continue
        _atomic_write_bytes(target, payload)
        files[suffix] = {
            "file": target.name,
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    _atomic_write_text(_manifest_path(root, version), json.dumps({
        "schema": 1, "version": version, "sidecars": files,
    }, ensure_ascii=False, indent=2))


def _read_sidecar_bundle(root: Path, version: str
                         ) -> dict[str, bytes | None] | None:
    manifest_path = _manifest_path(root, version)
    if not manifest_path.is_file():
        return None
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or data.get("version") != version:
        raise ValueError(f"配置版本旁路清单无效: {version}")
    entries = data.get("sidecars")
    if not isinstance(entries, dict):
        raise ValueError(f"配置版本旁路清单无效: {version}")
    state = {}
    for suffix in _SIDECAR_SUFFIXES:
        entry = entries.get(suffix)
        if entry is None:
            state[suffix] = None
            continue
        if not isinstance(entry, dict) or not entry.get("file"):
            raise ValueError(f"配置版本旁路项无效: {version}{suffix}")
        path = root / str(entry["file"])
        payload = path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != entry.get("sha256"):
            raise ValueError(f"配置版本旁路校验失败: {version}{suffix}")
        state[suffix] = payload
    return state


def _apply_sidecar_state(config_path: str | Path,
                         state: dict[str, bytes | None]) -> None:
    for suffix, payload in state.items():
        path = _sidecar_path(config_path, suffix)
        if payload is None:
            path.unlink(missing_ok=True)
        else:
            _atomic_write_bytes(path, payload)


def _remove_sidecars(config_path: str | Path) -> None:
    for suffix in _SIDECAR_SUFFIXES:
        _sidecar_path(config_path, suffix).unlink(missing_ok=True)


def _validate_with_sidecars(candidate: Path,
                            state: dict[str, bytes | None]) -> dict:
    _apply_sidecar_state(candidate, state)
    try:
        return _validate_file(candidate)
    finally:
        for suffix in _SIDECAR_SUFFIXES:
            _sidecar_path(candidate, suffix).unlink(missing_ok=True)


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
        match = VERSION_RE.fullmatch(child.stem)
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
            "bundled": _manifest_path(root, path.stem).is_file(),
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
    _apply_sidecar_state(draft_path, _sidecar_state(config_path))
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
            sidecars = _sidecar_state(source_path or config_path)
            current_bundle = (
                _read_sidecar_bundle(version_dir(config_path), current_version)
                if current_version else None)
            if (current_version
                    and _comparable_payload(data)
                    == _comparable_payload(current)
                    and current_bundle == sidecars):
                if source_path is not None:
                    source_path.unlink(missing_ok=True)
                    _remove_sidecars(source_path)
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
            _validate_with_sidecars(candidate_path, sidecars)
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
            _write_sidecar_bundle(root, version, sidecars)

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
            _apply_sidecar_state(config_path, sidecars)
            Path(config_path).with_suffix(".draft.yaml").unlink(missing_ok=True)
            _remove_sidecars(Path(config_path).with_suffix(".draft.yaml"))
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
            root = version_dir(config_path)
            target_sidecars = _read_sidecar_bundle(root, version)
            current_sidecars = _sidecar_state(config_path)
            if data.get("site_id") != current.get("site_id"):
                raise ValueError("site_id 不匹配，禁止回滚")
            if (str(current.get("_current_version", "")) == version
                    and (target_sidecars is None
                         or target_sidecars == current_sidecars)):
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
            _validate_with_sidecars(
                candidate_path,
                target_sidecars if target_sidecars is not None
                else current_sidecars)
            old_config = Path(config_path).read_bytes()
            try:
                _atomic_write_text(config_path, yaml.safe_dump(
                    data, allow_unicode=True, sort_keys=False,
                    default_flow_style=False))
                if target_sidecars is not None:
                    _apply_sidecar_state(config_path, target_sidecars)
            except Exception:
                _atomic_write_bytes(Path(config_path), old_config)
                _apply_sidecar_state(config_path, current_sidecars)
                raise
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
        version = path.stem
        path.unlink(missing_ok=True)
        _manifest_path(root, version).unlink(missing_ok=True)
        for suffix in _SIDECAR_SUFFIXES:
            _bundle_sidecar_path(root, version, suffix).unlink(missing_ok=True)
