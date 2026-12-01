"""场景规则注册表。app 按配置中的 scenario 名构建规则实例。"""
from __future__ import annotations

from ...config.models import ScenarioCfg
from .f01_gathering import F01GatheringRule
from .f02_fence import F02FenceRule
from .f03_school import F03SchoolRule
from .f04_junction import F04JunctionRule

BUILDERS = {
    "F01": F01GatheringRule,
    "F02": F02FenceRule,
    "F03": F03SchoolRule,
    "F04": F04JunctionRule,
}


def build_rule(cfg: ScenarioCfg):
    cls = BUILDERS.get(cfg.scenario)
    if cls is None:
        raise ValueError(f"未知场景: {cfg.scenario}")
    return cls(cfg)
