"""信控安全闸：K3 侧唯一允许触碰信号机的通道。

红线实现（对应需求 6.4）：
- 模式三态：off（真实输出关闭）/ shadow（影子运行，只记录不发送）/ sim（对接模拟器）；
- 白名单：junction/approach 不在配置内直接拒绝；
- 有效期：过期需求拒绝执行；已受理需求超期自动转 EXPIRED；
- 幂等：同 request_id 重发返回首次回执，不重复下发；
- 每个进口同时只有一个生效需求，新需求顶替旧需求（旧需求 CANCELLED）；
- K3 永不输出灯色，只提交"带有效期的需求"，相位安全由信号机侧负责。
"""
from __future__ import annotations

import time
import threading
from functools import wraps

from ..domain import SignalRequest, SignalRequestState, iso_from_ts
from .sim import JunctionSim

MODES = ("off", "shadow", "sim")


def _locked(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped


class SignalGate:
    def __init__(self, signal_cfg: dict, audit=None, time_guard=None):
        self.mode = str(signal_cfg.get("mode", "off"))
        if self.mode not in MODES:
            raise ValueError(f"非法信控模式: {self.mode!r}（可选 {MODES}）")
        self.junctions: dict[str, dict] = dict(signal_cfg.get("junctions", {}))
        self._audit = audit
        self._time_guard = time_guard
        self._lock = threading.RLock()
        self._ticker_stop = threading.Event()
        self._ticker = None
        self.sims: dict[str, JunctionSim] = {}
        if self.mode == "sim":
            self.sims = {jid: JunctionSim(jid, jcfg) for jid, jcfg in self.junctions.items()}
        # request_id -> {"req": SignalRequest, "receipt": dict}
        self._records: dict[str, dict] = {}
        # "junction:approach" -> request_id（当前生效需求）
        self._active: dict[str, str] = {}

    def start(self, interval_s: float = 0.25) -> None:
        """Run expiry checks independently of video-frame arrival."""
        with self._lock:
            if self._ticker is not None and self._ticker.is_alive():
                return
            self._ticker_stop.clear()
            self._ticker = threading.Thread(
                target=self._ticker_loop,
                args=(max(0.05, float(interval_s)),),
                name="k3-signal-expiry", daemon=True)
            self._ticker.start()

    def close(self) -> None:
        self._ticker_stop.set()
        ticker = self._ticker
        if ticker is not None and ticker.is_alive():
            ticker.join(timeout=1.0)
        self._ticker = None

    def _ticker_loop(self, interval_s: float) -> None:
        while not self._ticker_stop.wait(interval_s):
            now_mono = time.monotonic()
            self.tick(time.time(), now_mono=now_mono, advance_sim=False)

    # ---------------- 内部 ----------------

    def _log(self, action: str, **fields) -> None:
        if self._audit is not None:
            self._audit.log("signal_gate", action, **fields)

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"非法信控模式: {mode!r}（可选 {MODES}）")
        with self._lock:
            previous = self.mode
            self.mode = mode
            if mode == "sim":
                self.sims = {
                    jid: JunctionSim(jid, jcfg)
                    for jid, jcfg in self.junctions.items()
                }
            else:
                self.sims = {}
            self._log("mode_change", previous_mode=previous, mode=mode)

    def _receipt(self, req: SignalRequest, status: str, reason: str = "") -> dict:
        return {"request_id": req.request_id, "status": status, "reason": reason}

    def _whitelist_ok(self, req: SignalRequest) -> bool:
        jcfg = self.junctions.get(req.junction_id)
        return bool(jcfg) and req.approach_id in jcfg.get("approaches", [])

    def _time_allowed(self) -> bool:
        if self._time_guard is None:
            return True
        try:
            return bool(self._time_guard())
        except Exception:
            return False

    # ---------------- 对外 ----------------

    @_locked
    def submit(self, req: SignalRequest, now: float,
               now_mono: float | None = None) -> dict:
        """提交需求，返回回执。所有分支都记录回执，保证同 ID 重发幂等。"""
        old = self._records.get(req.request_id)
        if old is not None:
            return dict(old["receipt"])  # 幂等：重发返回首次回执

        submitted_mono = (
            float(now_mono) if now_mono is not None else time.monotonic())
        if req.observed_mono <= 0:
            req.observed_mono = submitted_mono
        if req.expires_mono <= 0:
            req.expires_mono = submitted_mono + max(0, req.ttl_ms) / 1000.0

        if not self._time_allowed():
            req.state = SignalRequestState.SUPPRESSED
            req.reason = "time_untrusted"
            receipt = self._receipt(req, "rejected", "time_untrusted")
        elif now >= req.expires_ts or submitted_mono >= req.expires_mono:
            req.state = SignalRequestState.EXPIRED
            receipt = self._receipt(req, "expired", "ttl_elapsed")
        elif not self._whitelist_ok(req):
            req.state = SignalRequestState.REJECTED
            receipt = self._receipt(req, "rejected", "approach_not_in_whitelist")
        elif self.mode == "off":
            req.state = SignalRequestState.SUPPRESSED
            req.reason = "output_disabled"
            receipt = self._receipt(req, "rejected", "output_disabled")
        elif self.mode == "shadow":
            # 影子模式：受理并记录，但不向信号机发送
            req.state = SignalRequestState.SUPPRESSED
            req.reason = "shadow_isolated"
            receipt = self._receipt(req, "accepted", "shadow_recorded")
        else:
            key = f"{req.junction_id}:{req.approach_id}"
            prev_id = self._active.get(key)
            if prev_id and prev_id in self._records:
                prev = self._records[prev_id]["req"]
                if prev.state in (SignalRequestState.ACCEPTED, SignalRequestState.SUBMITTED):
                    prev.state = SignalRequestState.CANCELLED
                    prev.reason = "superseded"
                    self._records[prev_id]["receipt"] = self._receipt(prev, "cancelled", "superseded")
                    self._log("cancel", request_id=prev_id, reason="superseded")
            # 学校黄闪是保持到时段结束的模式需求，不参与一次相位服务。
            if req.type != "school_warning":
                self.sims[req.junction_id].request(req.approach_id)
            req.state = SignalRequestState.ACCEPTED
            receipt = self._receipt(req, "accepted", "")
            self._active[key] = req.request_id

        self._records[req.request_id] = {
            "req": req, "receipt": receipt,
            "submitted_wall": float(now),
            "submitted_mono": submitted_mono,
        }
        self._log("submit", request_id=req.request_id, junction=req.junction_id,
                  approach=req.approach_id, type=req.type, mode=self.mode,
                  status=receipt["status"], reason=receipt["reason"])
        return dict(receipt)

    @_locked
    def cancel_by_approach(self, junction_id: str, approach_id: str) -> bool:
        """需求消失（车辆驶离/行人通过）时撤销生效需求。"""
        key = f"{junction_id}:{approach_id}"
        rid = self._active.pop(key, None)
        if rid is None or rid not in self._records:
            return False
        rec = self._records[rid]
        rec["req"].state = SignalRequestState.CANCELLED
        rec["req"].reason = "demand_cleared"
        rec["receipt"] = self._receipt(rec["req"], "cancelled", "demand_cleared")
        if self.mode == "sim" and junction_id in self.sims:
            self.sims[junction_id].cancel(approach_id)
        self._log("cancel", request_id=rid, reason="demand_cleared")
        return True

    @_locked
    def tick(self, now: float, now_mono: float | None = None, *,
             sim_time: float | None = None,
             advance_sim: bool = True) -> None:
        """推进：需求过期判定 + 模拟器相位推进 + 服务确认。"""
        sim_now = float(sim_time if sim_time is not None else now)
        if not self._time_allowed():
            for key, rid in list(self._active.items()):
                rec = self._records.get(rid)
                if rec is None:
                    continue
                req = rec["req"]
                if req.state is SignalRequestState.ACCEPTED:
                    req.state = SignalRequestState.CANCELLED
                    req.reason = "time_untrusted"
                    rec["receipt"] = self._receipt(
                        req, "cancelled", "time_untrusted")
                    sim = self.sims.get(req.junction_id)
                    if sim is not None and req.type != "school_warning":
                        sim.cancel(req.approach_id)
                    self._log(
                        "cancel", request_id=rid, reason="time_untrusted")
            self._active.clear()
        for rid, rec in self._records.items():
            req = rec["req"]
            elapsed = max(0.0, float(now) - rec["submitted_wall"])
            request_now_mono = (
                float(now_mono) if now_mono is not None
                else rec["submitted_mono"] + elapsed)
            if (req.state is SignalRequestState.ACCEPTED
                    and request_now_mono >= req.expires_mono):
                req.state = SignalRequestState.EXPIRED
                req.reason = "ttl_elapsed"
                rec["receipt"] = self._receipt(req, "expired", "ttl_elapsed")
                self._active.pop(f"{req.junction_id}:{req.approach_id}", None)
                self._log("expire", request_id=rid)
        if advance_sim:
            for sim in self.sims.values():
                sim.tick(sim_now)
        # 服务确认：生效需求对应的进口拿到绿灯 → SERVED
        for key, rid in list(self._active.items()):
            rec = self._records.get(rid)
            if rec is None or rec["req"].state is not SignalRequestState.ACCEPTED:
                continue
            req = rec["req"]
            if req.type == "school_warning":
                continue
            sim = self.sims.get(req.junction_id)
            if sim is not None and req.approach_id in sim.serving():
                req.state = SignalRequestState.SERVED
                self._active.pop(key, None)
                self._log("served", request_id=rid, junction=req.junction_id,
                          approach=req.approach_id)

    @_locked
    def readback(self, junction_id: str | None = None) -> dict:
        """独立回读通道。off/shadow 无相位可读。"""
        jid = junction_id or next(iter(self.junctions), None)
        sim = self.sims.get(jid) if jid else None
        warning = False
        for key, rid in self._active.items():
            if not key.startswith(f"{jid}:"):
                continue
            rec = self._records.get(rid)
            if (rec is not None and rec["req"].type == "school_warning"
                    and rec["req"].state is SignalRequestState.ACCEPTED):
                warning = True
                break
        return {
            "mode": self.mode,
            "link_status": {
                "sim": "simulated",
                "shadow": "shadow_only",
                "off": "disabled",
            }[self.mode],
            "junction_id": jid,
            "phase": sim.phase_name if sim else None,
            "sub_state": sim.state()["sub_state"] if sim else None,
            "warning_mode": "active" if warning else "off",
            "fault": None if self._time_allowed() else "time_untrusted",
            "control_allowed": self._time_allowed(),
            "source_ts": iso_from_ts(time.time()),
        }

    @_locked
    def record(self, request_id: str) -> dict | None:
        return self._records.get(request_id)

    @_locked
    def requests(self) -> list[SignalRequest]:
        return [rec["req"] for rec in self._records.values()]

    @_locked
    def request_data(self, request_id: str) -> dict | None:
        rec = self._records.get(request_id)
        if rec is None:
            return None
        req = rec["req"]
        return {
            "request_id": req.request_id,
            "junction_id": req.junction_id,
            "approach_id": req.approach_id,
            "type": req.type,
            "observed_at": req.observed_at,
            "expires_at": req.expires_at,
            "ttl_ms": req.ttl_ms,
            "quality": dict(req.quality),
            "config_version": req.config_version,
            "status": req.state.value,
            "reason": req.reason,
            "receipt": dict(rec["receipt"]),
        }

    @_locked
    def query_requests(self, *, request_id: str = "", junction_id: str = "",
                       approach_id: str = "", status: str = "",
                       page: int = 1, page_size: int = 50) -> tuple[list[dict], int]:
        page = max(1, int(page))
        page_size = min(200, max(1, int(page_size)))
        items = []
        for rid in reversed(list(self._records)):
            item = self.request_data(rid)
            if request_id and item["request_id"] != request_id:
                continue
            if junction_id and item["junction_id"] != junction_id:
                continue
            if approach_id and item["approach_id"] != approach_id:
                continue
            if status and item["status"] != status:
                continue
            items.append(item)
        total = len(items)
        start = (page - 1) * page_size
        return items[start:start + page_size], total
