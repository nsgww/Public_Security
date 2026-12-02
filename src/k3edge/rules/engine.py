"""规则引擎原语：命中结构与"计数+持续+滞回+冷却"状态机。

边界：只产出 RuleHit，副作用（落库/通知/信控）由 app 编排层执行。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from ..domain import Severity


@dataclass
class RuleHit:
    """规则命中。kind 约定：
    事件类  event_new / event_escalate / event_recover / event_close
    信控类  demand_on / demand_off
    payload 携带 zone_id / track_id / count / approach_id 等关联信息。
    """

    kind: str
    ts: float
    severity: Severity = Severity.WARN
    payload: dict = field(default_factory=dict)


class _Phase(Enum):
    IDLE = 0
    WARNED = 1
    ESCALATED = 2


class CountDurationRule:
    """人数/目标数阈值 + 持续时间 + 恢复滞回 + 冷却。F01 核心，亦可复用。

    抖动抑制：门限条件中断即重新计时；恢复后 cooldown_s 内不再触发。
    """

    def __init__(self, warn_n: int, warn_s: float, esc_n: int, esc_s: float,
                 rec_n: int, rec_s: float, cooldown_s: float = 0.0):
        self.warn_n, self.warn_s = warn_n, warn_s
        self.esc_n, self.esc_s = esc_n, esc_s
        self.rec_n, self.rec_s = rec_n, rec_s
        self.cooldown_s = cooldown_s
        self.phase = _Phase.IDLE
        self._warn_since: float | None = None
        self._esc_since: float | None = None
        self._rec_since: float | None = None
        self._cooldown_until: float = float("-inf")

    def reset_timing(self) -> None:
        """参数热更新后重新计时，避免沿用旧门限的累计时间。"""
        self._warn_since = None
        self._esc_since = None
        self._rec_since = None
        if self.phase is _Phase.IDLE:
            self._cooldown_until = float("-inf")

    def update(self, ts: float, count: int) -> RuleHit | None:
        if self.phase is _Phase.IDLE:
            if ts < self._cooldown_until:
                return None
            if count >= self.warn_n:
                if self._warn_since is None:
                    self._warn_since = ts
                if ts - self._warn_since >= self.warn_s:
                    self.phase = _Phase.WARNED
                    self._esc_since = None
                    self._rec_since = None
                    return RuleHit("event_new", ts, Severity.WARN, {"count": count})
            else:
                self._warn_since = None
            return None

        # 已触发（WARNED / ESCALATED）：先看恢复，再看升级
        if count < self.rec_n:
            if self._rec_since is None:
                self._rec_since = ts
            if ts - self._rec_since >= self.rec_s:
                self.phase = _Phase.IDLE
                self._warn_since = None
                self._rec_since = None
                self._cooldown_until = ts + self.cooldown_s
                return RuleHit("event_recover", ts, Severity.INFO, {"count": count})
        else:
            self._rec_since = None

        if self.phase is _Phase.WARNED:
            if count >= self.esc_n:
                if self._esc_since is None:
                    self._esc_since = ts
                if ts - self._esc_since >= self.esc_s:
                    self.phase = _Phase.ESCALATED
                    return RuleHit("event_escalate", ts, Severity.CRITICAL, {"count": count})
            else:
                self._esc_since = None
        return None
