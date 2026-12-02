"""授权系统时间状态与墙钟跳变监测。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone


class TimeAuthority:
    """读取 OS 时间同步状态，并检测墙钟相对单调时钟的跳变。"""

    def __init__(self, audit=None, *, probe=None, wall_clock=time.time,
                 monotonic=time.monotonic, interval_s: float = 1.0,
                 jump_threshold_s: float = 2.0, stable_samples: int = 3):
        self._audit = audit
        self._probe = probe or self._probe_os
        self._wall_clock = wall_clock
        self._monotonic = monotonic
        self._interval_s = max(0.1, float(interval_s))
        self._jump_threshold_s = max(0.1, float(jump_threshold_s))
        self._stable_samples = max(1, int(stable_samples))
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._last_pair = None
        self._last_probe_mono = float("-inf")
        self._sync_info = {
            "source": "unavailable", "sync_status": "unavailable",
            "synchronized": False, "offset_ms": None,
        }
        self._jump_latched = False
        self._jump_delta_ms = None
        self._stable_count = 0
        self._last_logged_status = None
        self._snapshot = {}
        self.sample()

    @staticmethod
    def _probe_os() -> dict:
        """Prefer chrony offset/source; fall back to OS synchronization state."""
        chronyc = shutil.which("chronyc")
        if chronyc:
            try:
                result = subprocess.run(
                    [chronyc, "tracking"], capture_output=True, text=True,
                    timeout=1.5, check=False,
                )
                if result.returncode == 0:
                    text = result.stdout
                    leap = re.search(r"^Leap status\s*:\s*(.+)$", text, re.M)
                    ref = re.search(r"^Reference ID\s*:\s*(.+)$", text, re.M)
                    offset = re.search(
                        r"^System time\s*:\s*([+-]?\d+(?:\.\d+)?)\s+seconds "
                        r"(fast|slow) of NTP time",
                        text, re.M | re.I)
                    leap_status = leap.group(1).strip() if leap else ""
                    synchronized = leap_status.lower() == "normal"
                    offset_ms = (
                        round(
                            float(offset.group(1))
                            * (1 if offset.group(2).lower() == "fast" else -1)
                            * 1000.0, 3)
                        if offset else None)
                    return {
                        "source": (
                            f"chrony:{ref.group(1).strip()}"
                            if ref else "chrony"),
                        "sync_status": (
                            "synchronized" if synchronized
                            else "unsynchronized"),
                        "synchronized": synchronized,
                        "offset_ms": offset_ms,
                    }
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

        marker = "/run/systemd/timesync/synchronized"
        if os.path.isfile(marker):
            source = "systemd-timesyncd"
            timedatectl = shutil.which("timedatectl")
            if timedatectl:
                try:
                    result = subprocess.run(
                        [timedatectl, "timesync-status"],
                        capture_output=True, text=True, timeout=1.5,
                        check=False)
                    if result.returncode == 0:
                        server = re.search(
                            r"^ServerName\s*:\s*(.+)$", result.stdout, re.M)
                        address = re.search(
                            r"^ServerAddress\s*:\s*(.+)$",
                            result.stdout, re.M)
                        identity = (
                            server.group(1).strip() if server
                            else address.group(1).strip() if address else "")
                        if identity:
                            source = f"systemd-timesyncd:{identity}"
                except (OSError, subprocess.SubprocessError):
                    pass
            return {
                "source": source,
                "sync_status": "synchronized",
                "synchronized": True,
                "offset_ms": None,
            }

        timedatectl = shutil.which("timedatectl")
        if timedatectl:
            try:
                result = subprocess.run(
                    [timedatectl, "show", "-p", "NTPSynchronized",
                     "-p", "NTP", "--value"],
                    capture_output=True, text=True, timeout=1.5, check=False,
                )
                if result.returncode == 0:
                    values = [value.strip().lower()
                              for value in result.stdout.splitlines()]
                    synchronized = bool(values and values[0] == "yes")
                    enabled = len(values) > 1 and values[1] == "yes"
                    return {
                        "source": (
                            "system-ntp" if enabled
                            else "system-clock"),
                        "sync_status": (
                            "synchronized" if synchronized
                            else "unsynchronized"),
                        "synchronized": synchronized,
                        "offset_ms": None,
                    }
            except (OSError, subprocess.SubprocessError):
                pass
        return {
            "source": "unavailable", "sync_status": "unavailable",
            "synchronized": False, "offset_ms": None,
        }

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._monitor_loop, name="k3-time-authority",
                daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(1.0, self._interval_s * 2))
        self._thread = None

    def _monitor_loop(self) -> None:
        while not self._stop.wait(self._interval_s):
            self.sample()

    def sample(self) -> dict:
        with self._lock:
            wall = float(self._wall_clock())
            mono = float(self._monotonic())
            if mono - self._last_probe_mono >= 10.0:
                try:
                    probed = dict(self._probe() or {})
                except Exception:
                    probed = {}
                self._sync_info = {
                    "source": str(probed.get("source") or "unavailable"),
                    "sync_status": str(
                        probed.get("sync_status") or "unavailable"),
                    "synchronized": bool(probed.get("synchronized", False)),
                    "offset_ms": probed.get("offset_ms"),
                }
                self._last_probe_mono = mono

            jump_delta_ms = None
            if self._last_pair is not None:
                last_wall, last_mono = self._last_pair
                delta = (wall - last_wall) - (mono - last_mono)
                if abs(delta) >= self._jump_threshold_s:
                    self._jump_latched = True
                    self._stable_count = 0
                    self._jump_delta_ms = round(delta * 1000.0, 3)
                    jump_delta_ms = self._jump_delta_ms
                elif self._sync_info["synchronized"] and self._jump_latched:
                    self._stable_count += 1
                    if self._stable_count >= self._stable_samples:
                        self._jump_latched = False
                        self._jump_delta_ms = None
                        self._stable_count = 0
                elif not self._sync_info["synchronized"]:
                    self._stable_count = 0
            self._last_pair = (wall, mono)

            if self._jump_latched:
                status = "clock_jump"
            else:
                status = self._sync_info["sync_status"]
            allowed = self._sync_info["synchronized"] and not self._jump_latched
            snapshot = {
                **self._sync_info,
                "status": status,
                "time_source": self._sync_info["source"],
                "sampled_at": datetime.fromtimestamp(
                    wall, timezone.utc).isoformat(timespec="milliseconds"),
                "wall_mono_delta_ms": (
                    jump_delta_ms if jump_delta_ms is not None
                    else self._jump_delta_ms),
                "clock_jump": self._jump_latched,
                "control_allowed": allowed,
                "alert": not allowed,
                "alert_reason": (
                    "clock_jump" if self._jump_latched
                    else None if self._sync_info["synchronized"]
                    else "time_sync_unavailable"
                    if status == "unavailable" else "time_unsynchronized"),
            }
            if status != self._last_logged_status:
                if self._audit is not None:
                    self._audit.log(
                        "time_authority", "time_status_changed",
                        status=status, source=snapshot["source"],
                        offset_ms=snapshot["offset_ms"],
                        control_allowed=allowed,
                        delta_ms=snapshot["wall_mono_delta_ms"])
                self._last_logged_status = status
            elif jump_delta_ms is not None and self._audit is not None:
                self._audit.log(
                    "time_authority", "clock_jump",
                    delta_ms=jump_delta_ms, source=snapshot["source"])
            self._snapshot = snapshot
            return dict(snapshot)

    def snapshot(self) -> dict:
        return self.sample()

    def control_allowed(self) -> bool:
        return bool(self.sample().get("control_allowed"))
