"""冒烟 07：信控安全闸（红线模块）。

覆盖：提交→受理→服务→回读 / 幂等重发 / 过期拒绝 / 白名单 /
相位互锁（黄灯全红过渡）/ 影子隔离 / 输出关闭 / 需求撤销。
"""
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.config import load_site  # noqa: E402
from k3edge.domain import SignalRequest, SignalRequestState, iso_from_ts  # noqa: E402
from k3edge.platform import AuditLog  # noqa: E402
from k3edge.signal_link import JunctionSim, SignalGate  # noqa: E402

T0 = 1_700_000_000.0


def make_req(rid: str, approach: str, ttl_ms: int = 8000, observed: float = T0,
             junction: str = "jct-demo") -> SignalRequest:
    return SignalRequest(
        request_id=rid, junction_id=junction, approach_id=approach,
        type="vehicle_present", observed_at=iso_from_ts(observed),
        expires_at=iso_from_ts(observed + ttl_ms / 1000.0), ttl_ms=ttl_ms,
        observed_ts=observed, expires_ts=observed + ttl_ms / 1000.0,
        config_version="site.demo-v1")


def main() -> None:
    site = load_site(str(ROOT / "config" / "site.demo.yaml"), apply_overrides=False)
    audit = AuditLog(str(Path(tempfile.mkdtemp(prefix="k3t07_")) / "audit.jsonl"))

    # ---------- 1. 提交→受理→服务→回读（进口已在绿灯相位，立即服务） ----------
    gate = SignalGate(site.signal, audit=audit)
    assert gate.mode == "sim"
    req = make_req("req-east-1", "east")
    receipt = gate.submit(req, T0)
    assert receipt["status"] == "accepted", receipt
    assert req.state is SignalRequestState.ACCEPTED
    gate.tick(T0 + 0.1)
    assert req.state is SignalRequestState.SERVED, f"东进口应立即被服务: {req.state}"
    rb = gate.readback()
    assert rb["mode"] == "sim" and rb["phase"] == "P1" and rb["fault"] is None
    assert rb["link_status"] == "simulated"
    records, total = gate.query_requests(request_id=req.request_id)
    assert total == 1 and len(records) == 1
    record = records[0]
    assert {
        "request_id", "junction_id", "approach_id", "type",
        "observed_at", "expires_at", "quality", "config_version",
    } <= record.keys()
    assert record["status"] == "served"
    assert record["receipt"]["status"] == "accepted"

    # ---------- 2. 幂等：同 request_id 重发返回首次回执，不重复下发 ----------
    req_dup = make_req("req-east-1", "east")
    r2 = gate.submit(req_dup, T0 + 1.0)
    assert r2["status"] == "accepted", r2
    assert len(gate.requests()) == 1, "重发不应产生新记录"
    assert gate.record("req-east-1")["req"] is req, "记录应保留首次请求"

    # ---------- 3. 白名单：未登记的进口直接拒绝 ----------
    bad = make_req("req-ghost", "ghost-approach")
    r3 = gate.submit(bad, T0 + 2.0)
    assert r3["status"] == "rejected" and r3["reason"] == "approach_not_in_whitelist"
    assert bad.state is SignalRequestState.REJECTED

    # ---------- 4. 过期：提交时已过期 → 拒绝；在途超期 → EXPIRED ----------
    old = make_req("req-old", "east", ttl_ms=1000, observed=T0 - 100)
    r4 = gate.submit(old, T0 + 3.0)
    assert r4["status"] == "expired" and old.state is SignalRequestState.EXPIRED

    gate2 = SignalGate(site.signal, audit=audit)
    gate2.tick(T0)                       # 模拟器起步：P1 绿灯
    north = make_req("req-north-1", "north", ttl_ms=2000)
    r5 = gate2.submit(north, T0)
    assert r5["status"] == "accepted"
    gate2.tick(T0 + 1.0)                 # P1 最短绿 4s 未到，需求等待中
    assert north.state is SignalRequestState.ACCEPTED
    gate2.tick(T0 + 2.5)                 # 超过 ttl → 过期，且不再服务
    assert north.state is SignalRequestState.EXPIRED
    gate2.tick(T0 + 30.0)                # 即使之后轮到 P2，过期需求不得复活
    assert north.state is SignalRequestState.EXPIRED

    # ---------- 5. 相位互锁：需求触发切换，必经黄灯 + 全红 ----------
    gate3 = SignalGate(site.signal, audit=audit)
    gate3.tick(T0)
    sim = gate3.sims["jct-demo"]
    gate3.submit(make_req("req-north-2", "north", ttl_ms=60000), T0)
    gate3.tick(T0 + 0.5)
    assert sim.phase_name == "P1", "最短绿期内不得切换"
    gate3.tick(T0 + 4.5)                 # 满足最短绿 → 进入黄灯
    assert sim.state()["sub_state"] == "yellow"
    assert sim.serving() == set(), "黄灯期间任何进口都无绿灯（互锁）"
    gate3.tick(T0 + 5.6)                 # 黄灯 1s → 全红
    assert sim.state()["sub_state"] == "all_red"
    assert sim.serving() == set(), "全红期间任何进口都无绿灯（互锁）"
    gate3.tick(T0 + 6.2)                 # 全红 0.5s → P2 绿灯
    assert sim.phase_name == "P2" and sim.state()["sub_state"] == "green"
    assert sim.serving() == {"north", "south"}
    assert gate3.record("req-north-2")["req"].state is SignalRequestState.SERVED
    assert gate3.readback()["phase"] == "P2"

    # ---------- 6. 影子模式：受理并记录，但绝不发送 ----------
    shadow_cfg = dict(site.signal)
    shadow_cfg["mode"] = "shadow"
    gate4 = SignalGate(shadow_cfg, audit=audit)
    req_s = make_req("req-shadow-1", "east")
    r6 = gate4.submit(req_s, T0)
    assert r6["status"] == "accepted" and r6["reason"] == "shadow_recorded"
    assert req_s.state is SignalRequestState.SUPPRESSED
    assert gate4.sims == {}, "影子模式不得创建模拟器/连接信号机"
    gate4.tick(T0 + 1.0)
    assert req_s.state is SignalRequestState.SUPPRESSED
    assert gate4.readback()["phase"] is None

    # ---------- 7. 输出关闭：一律拒绝 ----------
    off_cfg = dict(site.signal)
    off_cfg["mode"] = "off"
    gate5 = SignalGate(off_cfg, audit=audit)
    req_o = make_req("req-off-1", "east")
    r7 = gate5.submit(req_o, T0)
    assert r7["status"] == "rejected" and r7["reason"] == "output_disabled"
    assert req_o.state is SignalRequestState.SUPPRESSED

    # ---------- 7a. 时间源失可信：新请求拒绝，已有需求取消 ----------
    time_state = {"allowed": False}
    guarded = SignalGate(
        site.signal, audit=audit,
        time_guard=lambda: time_state["allowed"])
    time_bad = make_req("req-time-bad", "east")
    r_time_bad = guarded.submit(time_bad, T0)
    assert r_time_bad["status"] == "rejected"
    assert r_time_bad["reason"] == "time_untrusted"
    assert guarded.readback()["fault"] == "time_untrusted"
    time_state["allowed"] = True
    time_active = make_req("req-time-active", "east")
    assert guarded.submit(time_active, T0)["status"] == "accepted"
    time_state["allowed"] = False
    guarded.tick(T0 + 1.0)
    assert time_active.state is SignalRequestState.CANCELLED
    assert guarded.record(time_active.request_id)["receipt"]["reason"] == "time_untrusted"

    # ---------- 7b. TTL 只由单调时钟判断，并在无视频帧时自动过期 ----------
    monotonic_gate = SignalGate(site.signal, audit=audit)
    mono_req = make_req("req-mono-ttl", "north", ttl_ms=1000)
    monotonic_gate.submit(mono_req, T0, now_mono=100.0)
    monotonic_gate.tick(T0 + 500.0, now_mono=100.9)
    assert mono_req.state is SignalRequestState.ACCEPTED
    monotonic_gate.tick(T0 + 501.0, now_mono=101.0)
    assert mono_req.state is SignalRequestState.EXPIRED

    timer_gate = SignalGate(site.signal, audit=audit)
    timer_gate.start(interval_s=0.02)
    timer_req = make_req("req-no-frame-expiry", "north", ttl_ms=80)
    timer_gate.submit(timer_req, T0, now_mono=time.monotonic())
    time.sleep(0.15)
    assert timer_req.state is SignalRequestState.EXPIRED
    timer_gate.close()

    # ---------- 8. 需求撤销：车辆驶离后取消，且可重新提交 ----------
    gate6 = SignalGate(site.signal, audit=audit)
    gate6.tick(T0)
    req_c = make_req("req-cancel-1", "north", ttl_ms=60000)
    gate6.submit(req_c, T0)
    assert gate6.cancel_by_approach("jct-demo", "north") is True
    assert req_c.state is SignalRequestState.CANCELLED
    gate6.tick(T0 + 5.0)
    assert req_c.state is SignalRequestState.CANCELLED, "已取消需求不得再被服务"
    assert gate6.cancel_by_approach("jct-demo", "north") is False

    # ---------- 9. 模拟器自身：max_green 强制轮换 + 进口校验 ----------
    sim2 = JunctionSim("jct-x", site.signal["junctions"]["jct-demo"])
    sim2.tick(T0)
    assert sim2.request("ghost") is False
    sim2.tick(T0 + 12.5)                 # 无需求时 max_green=12 到期轮换
    assert sim2.state()["sub_state"] == "yellow"
    sim2.tick(T0 + 14.0)                 # 黄灯 1s → 全红
    assert sim2.state()["sub_state"] == "all_red"
    sim2.tick(T0 + 14.6)                 # 全红 0.5s → P2 绿灯
    assert sim2.phase_name == "P2" and sim2.state()["sub_state"] == "green"

    # 审计留痕：submit/served/expire/cancel 都有记录
    actions = {r["action"] for r in audit.tail(200)}
    assert {"submit", "served", "expire", "cancel"} <= actions, actions

    print("signal link ok")


if __name__ == "__main__":
    main()
