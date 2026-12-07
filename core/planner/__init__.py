"""双层动态路线规划子系统（零 OK-script 依赖，与固定路线彻底解耦）。

分层架构：
  - Tier-1 (target_selector.py) : 目标选择层（What/Which），基于配额紧迫度、产出、置信度、
                                  传送点加速可达成本与滞回防抖输出排序后的 TargetCandidate
  - Tier-2 (pathfinder.py)      : 路径规划层（How），基于 TerrainMap 的 8 邻域加权 A*、
                                  防穿角、视线平滑与传送点混合路由
  - Replanner (replanner.py)    : 7 类事件驱动动态重规划引擎与审计日志
  - Pipeline (pipeline.py)      : 统一门面 DynamicPlanner（L1 选点 + L2 寻路 + 不可达顺位降级）
"""
from core.planner.pathfinder import (
    PathPlanResult,
    PathfinderConfig,
    TerrainPathfinder,
)
from core.planner.pipeline import (
    DynamicPlanResult,
    DynamicPlanner,
)
from core.planner.replanner import (
    DynamicReplanner,
    ReplanConfig,
    ReplanContext,
    ReplanDecision,
    ReplanTrigger,
    min_distance_to_path,
)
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
    'PathfinderConfig',
    'PathPlanResult',
    'TerrainPathfinder',
    'ReplanTrigger',
    'ReplanConfig',
    'ReplanContext',
    'ReplanDecision',
    'DynamicReplanner',
    'min_distance_to_path',
    'DynamicPlanResult',
    'DynamicPlanner',
]
