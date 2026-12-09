"""Restricted JSON credential storage and RTSP runtime injection."""
from __future__ import annotations

import json
import hashlib
import os
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

_LOCK = threading.Lock()
_RUNTIME_CREDENTIALS: dict[str, dict] = {}


def credential_store_path(config_path: str | Path) -> Path:
    return Path(config_path).with_suffix(".credentials.json")


def stable_credential_ref(camera_id: str, stream: str = "") -> str:
    """Create a stable, non-secret reference scoped by the sidecar file."""
    identity = f"{camera_id}:{stream}".encode("utf-8")
    return "camera-" + hashlib.sha256(identity).hexdigest()[:20]


def split_uri_credentials(uri: str) -> tuple[str, dict | None]:
    """Return a redacted URI and decoded legacy userinfo, if present."""
    try:
        parsed = urlsplit(str(uri))
    except (TypeError, ValueError):
        return "", None
    clean = redact_uri(uri)
    if parsed.username is None:
        return clean, None
    return clean, {
        "username": unquote(parsed.username),
        "password": unquote(parsed.password or ""),
    }


def redact_uri(uri: str) -> str:
    """Remove user information from a URI before exposing or persisting it."""
    try:
        parsed = urlsplit(str(uri))
        if not parsed.hostname:
            return str(uri)
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        netloc = host + (f":{parsed.port}" if parsed.port else "")
        return urlunsplit((parsed.scheme, netloc, parsed.path,
                           parsed.query, parsed.fragment))
    except (ValueError, TypeError):
        return ""


def inject_uri_credentials(uri: str, credential: dict | None) -> str:
    """Inject credentials in memory only; callers must not persist the result."""
    if not credential:
        return redact_uri(uri)
    parsed = urlsplit(redact_uri(uri))
    username = quote(str(credential.get("username", "")), safe="")
    password = quote(str(credential.get("password", "")), safe="")
    if not username:
        return urlunsplit(parsed)
    auth = username + (f":{password}" if password else "")
    return urlunsplit((parsed.scheme, f"{auth}@{parsed.netloc}", parsed.path,
                       parsed.query, parsed.fragment))


def resolve_uri(uri: str, credential_ref: str,
                store: "CredentialStore | None") -> str:
    """Resolve a credential reference into an in-memory connection URI."""
    credential = store.get(credential_ref) if store and credential_ref else None
    return inject_uri_credentials(uri, credential)


def resolve_runtime_uri(camera_id: str, uri: str) -> str:
    """Inject a migrated credential only at the connection boundary."""
    return inject_uri_credentials(uri, _RUNTIME_CREDENTIALS.get(str(camera_id)))


def migrate_legacy_source(config_path: str | Path, camera_id: str,
                          raw: dict) -> bool:
    """Move URI userinfo into the restricted sidecar and redact ``raw``."""
    if not isinstance(raw, dict):
        return False
    store = CredentialStore(credential_store_path(config_path))
    changed = False
    primary_ref = str(raw.get("credential_ref", "")).strip()
    primary_credential: dict | None = None
    nodes = [
        ("", raw),
        ("inference", raw.get("inference_stream")),
        ("record", raw.get("record_stream")),
    ]
    for stream_name, node in nodes:
        if not isinstance(node, dict) or not node.get("uri"):
            continue
        clean_uri, credential = split_uri_credentials(str(node["uri"]))
        if credential is None:
            continue
        ref = str(node.get("credential_ref", "")).strip()
        if not ref:
            if not primary_ref or primary_credential in (None, credential):
                primary_ref = primary_ref or stable_credential_ref(camera_id)
                ref = primary_ref
            else:
                ref = stable_credential_ref(camera_id, stream_name)
        # Legacy YAML may remain redacted only in memory.  On later starts it
        # must not overwrite credentials that were updated through the UI.
        if store.get(ref) is None:
            store.set(ref, credential["username"], credential["password"])
        node["uri"] = clean_uri
        node["credential_ref"] = ref
        if primary_credential is None:
            primary_credential = credential
            primary_ref = ref
        changed = True
    if changed:
        raw["credential_ref"] = primary_ref
    active_ref = str(raw.get("credential_ref", "")).strip()
    if active_ref:
        credential = store.get(active_ref)
        if credential:
            _RUNTIME_CREDENTIALS[str(camera_id)] = credential
    return changed


class CredentialStore:
    """Atomic credential repository with an owner-only file mode."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"凭据仓库格式非法: {self.path}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"凭据仓库顶层必须是对象: {self.path}")
        return data

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        handle, tmp_name = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            os.chmod(tmp_name, 0o600)
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            try:
                os.close(handle)
            except OSError:
                pass
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def set(self, credential_ref: str, username: str, password: str,
            preserve_empty_password: bool = False) -> None:
        ref = str(credential_ref).strip()
        if not ref or len(ref) > 128:
            raise ValueError("credential_ref 必须为 1..128 字符")
        with _LOCK:
            data = self._load()
            existing = data.get(ref)
            resolved_password = str(password)
            if (preserve_empty_password and not resolved_password
                    and isinstance(existing, dict)):
                resolved_password = str(existing.get("password", ""))
            data[ref] = {
                "username": str(username),
                "password": resolved_password,
            }
            self._write(data)

    def get(self, credential_ref: str) -> dict | None:
        item = self._load().get(str(credential_ref))
        return dict(item) if isinstance(item, dict) else None

    def delete(self, credential_ref: str) -> bool:
        with _LOCK:
            data = self._load()
            existed = str(credential_ref) in data
            data.pop(str(credential_ref), None)
            if existed:
                self._write(data)
            return existed

    def public(self, credential_ref: str) -> dict:
        """Return API-safe metadata only."""
        return {"credential_ref": str(credential_ref),
                "configured": self.get(credential_ref) is not None}

