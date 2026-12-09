"""领域模型：全系统统一的数据结构。

边界：只做数据定义与序列化，不含业务逻辑。
跨模块传递的对象必须在这里定义，禁止模块间私传 dict。
"""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum


def iso_from_ts(ts: float) -> str:
    """epoch 秒 → ISO 8601（本地时区，毫秒精度）。"""
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="milliseconds")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


class ObjClass(str, Enum):
    PERSON = "person"
    VEHICLE = "vehicle"
    NON_MOTOR = "non_motor"


@dataclass(frozen=True)
class Detection:
    """单帧检测结果。坐标归一化 [0,1]，原点左上。"""

    cls: ObjClass
    conf: float
    x: float
    y: float
    w: float
    h: float

    @property
    def foot(self) -> tuple[float, float]:
        """脚点：计数与区域判定的基准点（底边中点）。"""
        return (self.x + self.w / 2.0, self.y + self.h)


@dataclass
class Track:
    """单路短时轨迹。trail 元素为 (ts, foot_x, foot_y)。"""

    track_id: int
    cls: ObjClass
    det: Detection
    first_seen: float
    last_seen: float
    hits: int = 1
    coast: int = 0  # 连续丢失帧数
    trail: list[tuple[float, float, float]] = field(default_factory=list)


@dataclass(frozen=True)
class PoseObservation:
    """与轨迹关联的短时姿态结果；关键点为归一化 [x,y,confidence]。"""

    track_id: int
    ts: float
    keypoints: list[list[float]]
    score: float
    model_version: str
    inference_ms: float = 0.0
    error: str = ""


@dataclass
class Frame:
    """视频帧。image 为 HxWx3 uint8（numpy），冒烟测试可为 None。"""

    seq: int
    ts: float        # 事件时间（epoch 秒，来自源时钟）
    mono: float      # time.monotonic() 秒，与事件墙钟分离
    image: object
    source_id: str
    width: int
    height: int
    media_ts: float | None = None
    arrival_wall_ts: float | None = None
    arrival_mono: float | None = None
    stream_role: str = "sub"


class EventStage(str, Enum):
    NEW = "new"              # 新建
    ESCALATED = "escalated"  # 已升级
    RECOVERED = "recovered"  # 已恢复
    CLOSED = "closed"        # 结案


class Severity(str, Enum):
    INFO = "info"
    WARN = "warn"
    CRITICAL = "critical"


@dataclass
class Event:
    """事件契约，字段与需求 9.1 对齐。"""

    event_id: str
    site_id: str
    camera_id: str
    scenario: str           # F01 / F02 / F03 / F04
    stage: EventStage
    severity: Severity
    event_time: str         # ISO 8601
    rule_version: str
    model_version: str
    zone_id: str = ""
    count: int = 0
    peak: int = 0
    quality: dict = field(default_factory=dict)
    evidence_ref: str = ""
    detail: dict = field(default_factory=dict)
    ack_by: str = ""
    ack_note: str = ""
    status_version: int = 1

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:16]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["stage"] = self.stage.value
        d["severity"] = self.severity.value
        non_operator_ack = {"", "system", "zone_update", "threshold_changed"}
        d["disposition_status"] = (
            "acknowledged"
            if self.ack_by and self.ack_by not in non_operator_ack
            else "pending"
        )
        return d


class SignalRequestState(str, Enum):
    WAITING = "waiting"        # 等待确认
    SUBMITTED = "submitted"    # 已提交
    ACCEPTED = "accepted"      # 已确认(受理)
    REJECTED = "rejected"      # 被拒绝
    EXPIRED = "expired"        # 过期
    CANCELLED = "cancelled"    # 已取消
    SERVED = "served"          # 已服务
    SUPPRESSED = "suppressed"  # 抑制(未授权/影子/异常)


@dataclass
class SignalRequest:
    """信控需求契约。K3 只提交带有效期的需求，永不输出灯色。"""

    request_id: str
    junction_id: str
    approach_id: str
    type: str                # vehicle_present / ped_cross
    observed_at: str         # ISO 8601
    expires_at: str          # ISO 8601
    ttl_ms: int
    observed_ts: float       # epoch 秒（内部计算用）
    expires_ts: float        # epoch 秒（内部计算用）
    observed_mono: float = 0.0
    expires_mono: float = 0.0
    quality: dict = field(default_factory=dict)
    config_version: str = ""
    state: SignalRequestState = SignalRequestState.WAITING
    reason: str = ""

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:16]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["state"] = self.state.value
        return d
