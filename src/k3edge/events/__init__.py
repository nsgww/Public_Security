"""事件中心：存储 / 证据（快照+短片） / 状态机。"""
from .clips import ClipBuffer, ClipRecorder
from .evidence import save_snapshot
from .manager import EventManager
from .store import EventStore

__all__ = ["EventStore", "EventManager", "ClipBuffer", "ClipRecorder", "save_snapshot"]
