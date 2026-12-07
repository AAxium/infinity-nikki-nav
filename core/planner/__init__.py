"""双层动态路线规划子系统（零 OK-script 依赖，与固定路线彻底解耦）。

分层架构：
  - Tier-1 (target_selector.py) : 目标选择层（What/Which），基于配额紧迫度、产出、置信度、
                                  传送点加速可达成本与滞回防抖输出排序后的 TargetCandidate
  - Tier-2 (pathfinder.py)      : 路径规划层（How，待 P3-02 实现），执行地形加权 A* 与视线平滑
"""
from core.planner.target_selector import (
    CollectionGoal,
    SelectionContext,
    TargetSelectionPolicy,
    TargetSelector,
)

__all__ = [
    'CollectionGoal',
    'SelectionContext',
    'TargetSelectionPolicy',
    'TargetSelector',
]
