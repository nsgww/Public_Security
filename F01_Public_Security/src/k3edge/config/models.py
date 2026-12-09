"""配置模型：与 YAML schema 一一对应。

边界：只定义结构与默认值，校验逻辑在 loader。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ZoneCfg:
    """空间条件。kind: polygon(区域) / line(方向线) / band(窄带, 用多边形表示)。"""

    zone_id: str
    kind: str
    points: list[list[float]]           # 归一化坐标
    attrs: dict = field(default_factory=dict)


@dataclass
class CameraCfg:
    camera_id: str
    source: str                          # synthetic / file / rtsp
    uri: str = ""                        # file 路径或 rtsp url（凭据引用, 不存明文）
    width: int = 640
    height: int = 360
    fps: int = 10
    scene: str = ""                      # synthetic 场景脚本名
    device_id: str = ""
    inference_stream: dict = field(default_factory=dict)
    record_stream: dict = field(default_factory=dict)
    credential_ref: str = ""
    asset: dict = field(default_factory=dict)


@dataclass
class ScenarioCfg:
    scenario: str                        # F01 / F02 / F03 / F04
    camera_id: str
    rule_version: str
    zones: list[ZoneCfg] = field(default_factory=list)
    params: dict = field(default_factory=dict)

    def zone(self, zone_id: str) -> ZoneCfg | None:
        for z in self.zones:
            if z.zone_id == zone_id:
                return z
        return None

    def zones_by_category(self, category: str) -> list[ZoneCfg]:
        """All zones matching a semantic role used by multi-zone scenarios."""
        return [z for z in self.zones
                if z.attrs.get("category", z.zone_id) == category]

    def zone_by_category(self, category: str) -> ZoneCfg | None:
        zones = self.zones_by_category(category)
        return zones[0] if zones else None

    def zones_by_kind(self, kind: str) -> list[ZoneCfg]:
        return [
            z for z in self.zones
            if z.kind == kind or (kind == "polygon" and z.kind == "rect")
        ]


@dataclass
class SiteCfg:
    site_id: str
    config_version: str
    cameras: list[CameraCfg] = field(default_factory=list)
    scenarios: list[ScenarioCfg] = field(default_factory=list)
    models: dict = field(default_factory=dict)   # 模型路径/后端/线程数（detector/pose/vlm）
    signal: dict = field(default_factory=dict)   # 信控对接参数（模式/相位/白名单）
    notify: dict = field(default_factory=dict)   # 通知外发参数（webhook/超时）
    evidence: dict = field(default_factory=dict) # 证据短片窗口（pre_s/post_s）
    tokens: dict = field(default_factory=dict)   # 演示角色令牌 role->token

    def camera(self, camera_id: str) -> CameraCfg | None:
        for c in self.cameras:
            if c.camera_id == camera_id:
                return c
        return None
