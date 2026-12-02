"""信号机模拟器：相位状态机，带冲突互锁 / 最短最长绿 / 黄灯 / 全红。

边界：只模拟信号机侧的相位控制行为，供安全闸在 sim 模式下对接；
真实信号机适配（M4）实现同样的 request/cancel/tick/state 接口。
相位安全（互锁、黄灯、全红）永远由本侧（信号机侧）保证，
K3 提交的任何需求都不可能直接点亮绿灯。
"""
from __future__ import annotations


class JunctionSim:
    """单路口相位机。

    cfg 结构（来自 signal.junctions[jid]）：
        approaches: [east, west, ...]
        phases: {P1: {approaches: [...], min_green: 4, max_green: 12}, ...}
        yellow_s / all_red_s: 过渡时长
    """

    def __init__(self, junction_id: str, cfg: dict):
        self.junction_id = junction_id
        self.approaches = list(cfg.get("approaches", []))
        self.phases: dict[str, dict] = dict(cfg.get("phases", {}))
        if not self.phases:
            raise ValueError(f"{junction_id}: 未配置相位")
        self.yellow_s = float(cfg.get("yellow_s", 1.0))
        self.all_red_s = float(cfg.get("all_red_s", 0.5))
        self._order = list(self.phases)
        self._cur = 0                      # 当前相位下标
        self._phase_since: float | None = None
        self._state = "green"              # green / yellow / all_red
        self._target: int | None = None    # 过渡完成后的目标相位
        self._request: str | None = None   # 挂起的进口需求（锁存，服务后清除）

    # ---------------- 查询 ----------------

    @property
    def phase_name(self) -> str:
        return self._order[self._cur]

    def serving(self) -> set[str]:
        """当前拿到绿灯的进口集合（黄/全红期间为空）。"""
        if self._state != "green" or self._phase_since is None:
            return set()
        return set(self.phases[self.phase_name].get("approaches", []))

    def state(self) -> dict:
        return {"phase": self.phase_name, "sub_state": self._state, "fault": None}

    # ---------------- 需求 ----------------

    def request(self, approach_id: str) -> bool:
        """锁存一个进口需求。进口不存在返回 False。"""
        if approach_id not in self.approaches:
            return False
        self._request = approach_id
        return True

    def cancel(self, approach_id: str) -> None:
        if self._request == approach_id:
            self._request = None

    # ---------------- 推进 ----------------

    def _phase_for(self, approach_id: str) -> int | None:
        for i, name in enumerate(self._order):
            if approach_id in self.phases[name].get("approaches", []):
                return i
        return None

    def _begin_transition(self, target: int, now: float) -> None:
        self._target = target
        self._state = "yellow"
        self._phase_since = now

    def tick(self, now: float) -> None:
        if self._phase_since is None:
            self._phase_since = now
            return
        elapsed = now - self._phase_since
        cur = self.phases[self.phase_name]

        if self._state == "green":
            if self._request is not None and self._request in cur.get("approaches", []):
                # 需求进口已在放行：视为已被服务，清除锁存
                self._request = None
            if self._request is not None:
                tgt = self._phase_for(self._request)
                if tgt is not None and tgt != self._cur and elapsed >= float(cur.get("min_green", 0)):
                    self._begin_transition(tgt, now)
                    return
            if elapsed >= float(cur.get("max_green", 60)):
                self._begin_transition((self._cur + 1) % len(self._order), now)
        elif self._state == "yellow":
            if elapsed >= self.yellow_s:
                self._state = "all_red"
                self._phase_since = now
        elif self._state == "all_red":
            if elapsed >= self.all_red_s:
                self._cur = self._target if self._target is not None else self._cur
                self._target = None
                self._state = "green"
                self._phase_since = now
