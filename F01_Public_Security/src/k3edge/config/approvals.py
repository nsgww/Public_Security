"""Hash-bound, durable approval state machine for configuration drafts."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from .versions import get_draft

_LOCK = threading.RLock()
MAX_APPROVALS = 200


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(
        timespec="seconds")


def _draft_hash(config_path: str) -> str:
    draft = get_draft(config_path)
    if draft is None:
        raise ValueError("draft_not_found")
    encoded = json.dumps(
        draft, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _path(config_path: str) -> Path:
    return Path(config_path).with_suffix(".approvals.json")


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        value = {}
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("approval_store_invalid") from exc
    items = value.get("approvals", {}) if isinstance(value, dict) else {}
    if not isinstance(items, dict):
        raise ValueError("approval_store_invalid")
    return {"schema": 1, "approvals": items}


def _write(path: Path, value: dict) -> None:
    handle, temporary = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _record(store: dict, approval_id: str) -> dict:
    record = store["approvals"].get(str(approval_id))
    if record is None:
        raise ValueError("approval_not_found")
    return record


def submit(config_path: str, actor: str) -> dict:
    actor = str(actor).strip()
    if not actor:
        raise ValueError("applicant_required")
    digest = _draft_hash(config_path)
    now = _now()
    approval_id = hashlib.sha256(
        f"{digest}\0{actor}\0{now}\0{secrets.token_hex(16)}".encode()
    ).hexdigest()
    record = {"approval_id": approval_id, "status": "pending",
              "draft_sha256": digest, "applicant": actor,
              "submitted_at": now}
    path = _path(config_path)
    with _LOCK:
        store = _read(path)
        store["approvals"][approval_id] = record
        ordered = sorted(
            store["approvals"].items(),
            key=lambda item: str(item[1].get("submitted_at", "")),
            reverse=True)[:MAX_APPROVALS]
        store["approvals"] = dict(ordered)
        _write(path, store)
    return copy.deepcopy(record)


def approve(config_path: str, approval_id: str, actor: str,
            role: str) -> dict:
    if str(role).lower() != "admin":
        raise PermissionError("admin_role_required")
    path = _path(config_path)
    with _LOCK:
        store = _read(path)
        record = _record(store, approval_id)
        if record.get("status") != "pending":
            raise ValueError("approval_not_pending")
        if str(actor) == record.get("applicant"):
            raise PermissionError("self_approval_forbidden")
        record.update({"status": "approved", "reviewer": str(actor),
                       "reviewed_at": _now()})
        _write(path, store)
        return copy.deepcopy(record)


def reject(config_path: str, approval_id: str, actor: str,
           role: str = "admin", reason: str = "") -> dict:
    if str(role).lower() != "admin":
        raise PermissionError("admin_role_required")
    path = _path(config_path)
    with _LOCK:
        store = _read(path)
        record = _record(store, approval_id)
        if record.get("status") != "pending":
            raise ValueError("approval_not_pending")
        if str(actor) == record.get("applicant"):
            raise PermissionError("self_review_forbidden")
        record.update({"status": "rejected", "reviewer": str(actor),
                       "reviewed_at": _now(), "reason": str(reason)})
        _write(path, store)
        return copy.deepcopy(record)


def list_approvals(config_path: str, status: str | None = None) -> dict:
    with _LOCK:
        records = [copy.deepcopy(item)
                   for item in _read(_path(config_path))["approvals"].values()]
    if status is not None:
        records = [item for item in records
                   if item.get("status") == str(status)]
    records.sort(key=lambda item: str(item.get("submitted_at", "")),
                 reverse=True)
    return {"items": records}


def validate(config_path: str, approval_id: str) -> dict:
    path = _path(config_path)
    digest = _draft_hash(config_path)
    with _LOCK:
        store = _read(path)
        record = _record(store, approval_id)
        if record.get("status") != "approved":
            raise ValueError("approval_not_approved")
        if record.get("draft_sha256") != digest:
            raise ValueError("draft_changed_since_approval")
        return copy.deepcopy(record)


def idempotent_result(config_path: str, approval_id: str) -> dict | None:
    with _LOCK:
        record = _record(_read(_path(config_path)), approval_id)
        result = record.get("publish_result")
        if record.get("status") != "consumed" or not isinstance(result, dict):
            return None
        data = copy.deepcopy(result)
        data.update({"approval_id": str(approval_id), "idempotent": True})
        return data


def consume_success(config_path: str, approval_id: str, actor: str,
                    draft_sha256: str, result: dict) -> dict:
    if not isinstance(result, dict):
        raise TypeError("publish_result_invalid")
    path = _path(config_path)
    with _LOCK:
        store = _read(path)
        record = _record(store, approval_id)
        if record.get("status") != "approved":
            raise ValueError("approval_not_approved")
        if record.get("draft_sha256") != str(draft_sha256):
            raise ValueError("draft_changed_since_approval")
        record.update({
            "status": "consumed", "consumed_by": str(actor),
            "consumed_at": _now(), "publish_result": copy.deepcopy(result),
        })
        _write(path, store)
        return copy.deepcopy(record)


def consume(config_path: str, approval_id: str,
            actor: str = "") -> dict:
    """Backward-compatible immediate consume; new publish flow uses success."""
    record = validate(config_path, approval_id)
    return consume_success(
        config_path, approval_id, actor, record["draft_sha256"], {})


def list(config_path: str, status: str | None = None) -> dict:
    return list_approvals(config_path, status)
