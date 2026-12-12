"""Recent manual and ONVIF RTSP URI history (credentials are never persisted)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from .sources import normalize_rtsp_source

MAX_RTSP_HISTORY = 10
_LOCK = threading.Lock()


def rtsp_history_path(config_path: str | Path) -> Path:
    return Path(config_path).with_suffix(".rtsp_history.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class RtspHistoryStore:
    def __init__(self, path: str | Path, site_id: str = ""):
        self.path = Path(path)
        self.site_id = str(site_id or "")

    def list(self) -> list[dict]:
        data = self._load()
        items = [self._public_item(item) for item in data["items"]]
        return items[:MAX_RTSP_HISTORY]

    def record(self, uri: str, *, source: str, camera_id: str = "",
               label: str = "", endpoint: str = "") -> dict | None:
        try:
            clean_uri = normalize_rtsp_source({"uri": uri})["uri"]
        except (ValueError, TypeError):
            return None
        kind = "onvif" if source == "onvif" else "manual"
        with _LOCK:
            data = self._load()
            previous = next(
                (item for item in data["items"] if item.get("uri") == clean_uri),
                None)
            use_count = int((previous or {}).get("use_count", 0)) + 1
            entry = {
                "uri": clean_uri,
                "source": kind,
                "camera_id": str(camera_id or ""),
                "label": str(label or "")[:120],
                "endpoint": str(endpoint or "")[:300],
                "last_used_at": _now_iso(),
                "use_count": use_count,
            }
            items = [item for item in data["items"]
                     if item.get("uri") != clean_uri]
            data["items"] = [entry, *items][:MAX_RTSP_HISTORY]
            if self.site_id:
                data["site_id"] = self.site_id
            self._write(data)
            return self._public_item(entry)

    def _load(self) -> dict:
        if not self.path.exists():
            return {"items": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"items": []}
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            return {"items": []}
        items = [
            item for item in raw["items"]
            if isinstance(item, dict) and str(item.get("uri", "")).lower().startswith(
                ("rtsp://", "rtsps://"))
        ]
        items.sort(key=lambda item: str(item.get("last_used_at", "")), reverse=True)
        return {"site_id": raw.get("site_id", ""), "items": items}

    @staticmethod
    def _public_item(item: dict) -> dict:
        return {
            "uri": str(item.get("uri", "")),
            "source": str(item.get("source", "manual")),
            "camera_id": str(item.get("camera_id", "")),
            "label": str(item.get("label", "")),
            "endpoint": str(item.get("endpoint", "")),
            "last_used_at": str(item.get("last_used_at", "")),
            "use_count": int(item.get("use_count", 1)),
        }

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp_name = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
