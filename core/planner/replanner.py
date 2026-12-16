"""事件驱动动态重规划引擎（零 OK-script 依赖）。

覆盖 7 类动态重规划触发事件：
  1. TARGET_COLLECTED        : 当前目标已成功采集 -> FULL_RESELECT
  2. TARGET_UNAVAILABLE      : 当前目标失效/被采走 -> 屏蔽点位 + FULL_RESELECT
  3. NEW_RESOURCE_DISCOVERED : 途中发现新资源点 -> 仅在更优且属未满额材料时 FULL_RESELECT
  4. PATH_BLOCKED            : 前方受阻/新增动态障碍 -> 更新地形与 DB + 临时降权 + 重规划
  5. OFF_ROUTE               : 偏离规划航线超阈值（带冷却防抖） -> PATH_ONLY（保目标不震荡）
  6. REGION_CHANGED          : 玩家所在区域变化 -> FULL_RESELECT
  7. GOAL_CHANGED            : 采集配额或进度变更 -> FULL_RESELECT
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
import time
from typing import Any, Dict, Optional, Sequence

from core.contracts import (
    PlannedPath,
    ResourceNode,
    ResourceStatus,
    TargetCandidate,
    WorldCoord,
)
from core.mapping.coords import world_distance
from core.mapping.terrain import DynamicObstacle, TerrainMap
from core.planner.target_selector import CollectionGoal
from core.resource.manager import ResourceManager
from core.storage.db import NavDatabase


class ReplanTrigger(str, Enum):
    """7 类标准动态重规划触发事件。"""

    TARGET_COLLECTED = 'TARGET_COLLECTED'
    TARGET_UNAVAILABLE = 'TARGET_UNAVAILABLE'
    NEW_RESOURCE_DISCOVERED = 'NEW_RESOURCE_DISCOVERED'
    PATH_BLOCKED = 'PATH_BLOCKED'
    OFF_ROUTE = 'OFF_ROUTE'
    REGION_CHANGED = 'REGION_CHANGED'
    GOAL_CHANGED = 'GOAL_CHANGED'


@dataclass(frozen=True)
class ReplanConfig:
    """动态重规划防抖、偏航阈值与受阻降权配置。"""

    off_route_threshold_world: float = 15.0
    off_route_cooldown_sec: float = 2.0
    discovery_distance_advantage_ratio: float = 0.75
    blocked_target_penalty: float = 0.6
    unavailable_retry_after_sec: float = 300.0


@dataclass
class ReplanContext:
    """重规划判定输入上下文。"""

    player_coord: WorldCoord
    region_id: str
    goal: CollectionGoal
    current_target: Optional[TargetCandidate] = None
    current_path: Optional[PlannedPath] = None
    last_replan_ts: float = 0.0
    now_ts: float = 0.0


@dataclass(frozen=True)
class ReplanDecision:
    """动态重规划结构化决策输出。"""

    should_replan: bool
    replan_scope: str                                    # 'FULL_RESELECT' | 'PATH_ONLY' | 'NONE'
    trigger: Optional[ReplanTrigger] = None
    reason: str = ''
    penalized_node_id: Optional[str] = None
    excluded_node_id: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)


def _point_to_segment_distance(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    vx = bx - ax
    vy = by - ay
    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * vx + (py - ay) * vy) / seg_len_sq
    t = max(0.0, min(1.0, t))
    proj_x = ax + t * vx
    proj_y = ay + t * vy
    return math.hypot(px - proj_x, py - proj_y)


def min_distance_to_path(coord: WorldCoord, waypoints: Sequence[WorldCoord]) -> float:
    """计算世界坐标到航点折线的最短欧氏距离。"""
    if not waypoints:
        return math.inf
    if len(waypoints) == 1:
        if waypoints[0].region_id != coord.region_id:
            return math.inf
        return world_distance(coord, waypoints[0])
    best = math.inf
    for a, b in zip(waypoints, waypoints[1:]):
        if a.region_id != coord.region_id or b.region_id != coord.region_id:
            continue
        d = _point_to_segment_distance(
            float(coord.x),
            float(coord.y),
            float(a.x),
            float(a.y),
            float(b.x),
            float(b.y),
        )
        if d < best:
            best = d
    return best


class DynamicReplanner:
    """事件驱动动态重规划决策器与审计日志写入器。"""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        db: Optional[NavDatabase] = None,
        config: Optional[ReplanConfig] = None,
    ) -> None:
        self._resource_manager: Optional[ResourceManager] = resource_manager
        self._db: Optional[NavDatabase] = db
        self._config: ReplanConfig = config or ReplanConfig()

    @property
    def config(self) -> ReplanConfig:
        return self._config

    def evaluate_trigger(
        self,
        context: ReplanContext,
        trigger: Optional[ReplanTrigger] = None,
        *,
        discovered_node: Optional[ResourceNode] = None,
        new_obstacle: Optional[DynamicObstacle] = None,
        terrain_map: Optional[TerrainMap] = None,
        unavailable_reason: str = 'target_unavailable',
    ) -> ReplanDecision:
        """评估触发事件或当前状态几何偏差，返回分级重规划决策。"""
        now_ts = float(context.now_ts if context.now_ts > 0.0 else time.time())
        cur_target = context.current_target
        cur_target_id = cur_target.node_id if cur_target is not None else None

        # 只要携带新动态障碍（无论 PATH_BLOCKED 还是 Stage-3 TARGET_UNAVAILABLE），统一注册至地形与 DB
        registered_obs_id: Optional[str] = None
        if new_obstacle is not None:
            registered_obs_id = new_obstacle.obstacle_id
            if terrain_map is not None and new_obstacle.region_id == terrain_map.region_id:
                terrain_map.add_dynamic_obstacle(new_obstacle)
            if self._db is not None:
                self._db.upsert_obstacle_hotspot(new_obstacle)

        # 1. TARGET_COLLECTED
        if trigger == ReplanTrigger.TARGET_COLLECTED:
            return ReplanDecision(
                should_replan=True,
                replan_scope='FULL_RESELECT',
                trigger=ReplanTrigger.TARGET_COLLECTED,
                reason='current_target_collected',
                excluded_node_id=cur_target_id,
            )

        # 2. TARGET_UNAVAILABLE（联动 ResourceManager 即时屏蔽失效点位）
        if trigger == ReplanTrigger.TARGET_UNAVAILABLE:
            if self._resource_manager is not None and cur_target_id is not None:
                existing = self._resource_manager.get_node(cur_target_id)
                if existing is not None and existing.status == ResourceStatus.AVAILABLE:
                    self._resource_manager.mark_unavailable(
                        cur_target_id,
                        reason=unavailable_reason,
                        now_ts=now_ts,
                        retry_after_sec=self._config.unavailable_retry_after_sec,
                    )
            details: Dict[str, Any] = {'unavailable_reason': unavailable_reason}
            if registered_obs_id is not None:
                details['obstacle_id'] = registered_obs_id
            return ReplanDecision(
                should_replan=True,
                replan_scope='FULL_RESELECT',
                trigger=ReplanTrigger.TARGET_UNAVAILABLE,
                reason=f'target_unavailable:{unavailable_reason}',
                excluded_node_id=cur_target_id,
                details=details,
            )

        # 3. REGION_CHANGED
        if trigger == ReplanTrigger.REGION_CHANGED or (
            cur_target is not None and context.player_coord.region_id != cur_target.coord.region_id
            and trigger is None
        ):
            return ReplanDecision(
                should_replan=True,
                replan_scope='FULL_RESELECT',
                trigger=ReplanTrigger.REGION_CHANGED,
                reason=f'region_changed_to:{context.region_id}',
            )

        # 4. GOAL_CHANGED
        if trigger == ReplanTrigger.GOAL_CHANGED:
            return ReplanDecision(
                should_replan=True,
                replan_scope='FULL_RESELECT',
                trigger=ReplanTrigger.GOAL_CHANGED,
                reason='collection_goal_updated',
            )

        # 5. NEW_RESOURCE_DISCOVERED
        if trigger == ReplanTrigger.NEW_RESOURCE_DISCOVERED:
            if discovered_node is None:
                return ReplanDecision(
                    should_replan=False,
                    replan_scope='NONE',
                    trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                    reason='no_discovered_node_provided',
                )
            goal = context.goal
            if (
                discovered_node.status != ResourceStatus.AVAILABLE
                or goal.remaining_for(discovered_node.material_type) <= 0
                or float(discovered_node.confidence) < float(goal.min_confidence)
                or (goal.allowed_regions is not None and discovered_node.region_id not in goal.allowed_regions)
            ):
                return ReplanDecision(
                    should_replan=False,
                    replan_scope='NONE',
                    trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                    reason='discovered_node_not_needed_or_filtered',
                    details={'discovered_node_id': discovered_node.node_id},
                )
            if cur_target is None:
                return ReplanDecision(
                    should_replan=True,
                    replan_scope='FULL_RESELECT',
                    trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                    reason='discovered_node_without_active_target',
                    details={'discovered_node_id': discovered_node.node_id},
                )
            if (
                discovered_node.region_id == context.player_coord.region_id
                and cur_target.coord.region_id == context.player_coord.region_id
            ):
                dist_new = world_distance(context.player_coord, discovered_node.coord)
                dist_cur = world_distance(context.player_coord, cur_target.coord)
                ratio = self._config.discovery_distance_advantage_ratio
                if dist_new < dist_cur * ratio:
                    return ReplanDecision(
                        should_replan=True,
                        replan_scope='FULL_RESELECT',
                        trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                        reason=f'closer_resource_discovered:{dist_new:.1f}<{dist_cur:.1f}*{ratio:.2f}',
                        details={
                            'discovered_node_id': discovered_node.node_id,
                            'dist_new': dist_new,
                            'dist_cur': dist_cur,
                        },
                    )
            return ReplanDecision(
                should_replan=False,
                replan_scope='NONE',
                trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                reason='discovered_node_not_superior_keep_current',
                details={'discovered_node_id': discovered_node.node_id},
            )

        # 6. PATH_BLOCKED（已统一注册动态障碍，施加临时受阻降权并触发重规划）
        if trigger == ReplanTrigger.PATH_BLOCKED:
            return ReplanDecision(
                should_replan=True,
                replan_scope='FULL_RESELECT',
                trigger=ReplanTrigger.PATH_BLOCKED,
                reason='path_blocked_by_obstacle',
                penalized_node_id=cur_target_id,
                details={'obstacle_id': registered_obs_id},
            )

        # 7. OFF_ROUTE（显式触发或被动几何巡检）
        if trigger == ReplanTrigger.OFF_ROUTE or trigger is None:
            # 被动巡检时先检查当前路径视线是否被新障碍截断
            if (
                trigger is None
                and terrain_map is not None
                and context.current_path is not None
                and len(context.current_path.waypoints) >= 2
            ):
                for a, b in zip(context.current_path.waypoints, context.current_path.waypoints[1:]):
                    if not terrain_map.is_line_of_sight_clear(a, b, now_monotonic=now_ts):
                        return ReplanDecision(
                            should_replan=True,
                            replan_scope='FULL_RESELECT',
                            trigger=ReplanTrigger.PATH_BLOCKED,
                            reason='active_path_los_blocked',
                            penalized_node_id=cur_target_id,
                        )

            if context.current_path is not None and context.current_path.waypoints:
                dev = min_distance_to_path(context.player_coord, context.current_path.waypoints)
                cooled_down = (
                    context.last_replan_ts <= 0.0
                    or (now_ts - float(context.last_replan_ts)) >= self._config.off_route_cooldown_sec
                )
                if dev > self._config.off_route_threshold_world and cooled_down:
                    return ReplanDecision(
                        should_replan=True,
                        replan_scope='PATH_ONLY',
                        trigger=ReplanTrigger.OFF_ROUTE,
                        reason=f'off_route_deviation:{dev:.2f}>{self._config.off_route_threshold_world:.2f}',
                        details={'deviation_world': dev},
                    )
                if trigger == ReplanTrigger.OFF_ROUTE:
                    return ReplanDecision(
                        should_replan=False,
                        replan_scope='NONE',
                        trigger=ReplanTrigger.OFF_ROUTE,
                        reason='off_route_within_threshold_or_cooldown',
                        details={'deviation_world': dev, 'cooled_down': cooled_down},
                    )

        return ReplanDecision(
            should_replan=False,
            replan_scope='NONE',
            trigger=None,
            reason='no_replan_needed',
        )

    def record_replan_event(
        self,
        region_id: str,
        decision: ReplanDecision,
        old_target_id: Optional[str],
        new_target_id: Optional[str],
        timestamp: Optional[float] = None,
        extra_details: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """将实际执行的重规划决策写入 NavDatabase.replan_events 审计日志。"""
        if self._db is None or not decision.should_replan:
            return None
        details = dict(decision.details)
        details['replan_scope'] = decision.replan_scope
        details['reason'] = decision.reason
        if extra_details:
            details.update(extra_details)
        trigger_name = decision.trigger.value if decision.trigger is not None else 'UNKNOWN'
        return self._db.add_replan_event(
            region_id=region_id,
            trigger_reason=trigger_name,
            old_target_id=old_target_id,
            new_target_id=new_target_id,
            timestamp=timestamp,
            details=details,
        )
