"""信控链路：安全闸 + 信号机模拟器。"""
from .gate import SignalGate
from .sim import JunctionSim

__all__ = ["SignalGate", "JunctionSim"]
