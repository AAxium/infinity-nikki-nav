"""Tier-1 动态目标选择器（只负责选目标 What/Which，严禁耦合 A* 网格寻路与固定路线）。

核心公式：
  utility_score = (effective_yield * urgency_weight * confidence_factor)
                  / (est_travel_s * time_cost_weight + default_collect_sec + time_epsilon_sec)

特性：
  1. 多材料配额管理与自动满额过滤（全部达标返回空列表）
  2. 直达 vs 最近已解锁传送点快速可达时间启发式估算
  3. 有效产出截断 effective_yield = min(node.expected_yield, remaining_quota)
  4. 当前锁定目标滞回防抖（1 + hysteresis_bonus_ratio）与受阻临时降权
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Dict, List, Optional, Sequence, Set

from core.contracts import ResourceNode, ResourceStatus, TargetCandidate, WorldCoord
from core.mapping.coords import world_distance
from core.mapping.waypoints import WaypointGraph
from core.resource.manager import ResourceManager


@dataclass
class CollectionGoal:
    """多材料采集配额与约束条件。"""

    target_counts: Dict[str, int]
    collected_counts: Dict[str, int] = field(default_factory=dict)
    allowed_regions: Optional[Set[str]] = None
    min_confidence: float = 0.0
    allow_teleport: bool = True

    def __post_init__(self) -> None:
        for mat, qty in self.target_counts.items():
            if int(qty) < 0:
                raise ValueError(f'目标配额不能为负: {mat!r}={qty}')
        if not (0.0 <= float(self.min_confidence) <= 1.0):
            raise ValueError(f'min_confidence 必须在 [0.0, 1.0] 范围内: {self.min_confidence}')

    def remaining_for(self, material_type: str) -> int:
        target = int(self.target_counts.get(material_type, 0))
        collected = int(self.collected_counts.get(material_type, 0))
        return max(0, target - collected)

    def remaining_ratio(self, material_type: str) -> float:
        target = int(self.target_counts.get(material_type, 0))
        if target <= 0:
            return 0.0
        return self.remaining_for(material_type) / float(target)

    def pending_materials(self) -> List[str]:
        return [mat for mat in self.target_counts if self.remaining_for(mat) > 0]

    def is_completed(self) -> bool:
        return len(self.pending_materials()) == 0


@dataclass(frozen=True)
class TargetSelectionPolicy:
    """目标收益-成本评估与滞回防抖策略参数。"""

    move_speed_world_per_sec: float = 12.0
    default_collect_sec: float = 2.0
    time_cost_weight: float = 1.0
    urgency_exponent: float = 1.0
    confidence_weight: float = 1.0
    teleport_overhead_sec: float = 4.0
    hysteresis_bonus_ratio: float = 0.15
    time_epsilon_sec: float = 1.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.move_speed_world_per_sec) or self.move_speed_world_per_sec <= 0.0:
            raise ValueError(f'move_speed_world_per_sec 必须大于 0: {self.move_speed_world_per_sec}')
        if not math.isfinite(self.time_cost_weight) or self.time_cost_weight <= 0.0:
            raise ValueError(f'time_cost_weight 必须大于 0: {self.time_cost_weight}')
        if not math.isfinite(self.teleport_overhead_sec) or self.teleport_overhead_sec < 0.0:
            raise ValueError(f'teleport_overhead_sec 不能为负: {self.teleport_overhead_sec}')
        if not math.isfinite(self.hysteresis_bonus_ratio) or self.hysteresis_bonus_ratio < 0.0:
            raise ValueError(f'hysteresis_bonus_ratio 不能为负: {self.hysteresis_bonus_ratio}')
        if not math.isfinite(self.time_epsilon_sec) or self.time_epsilon_sec <= 0.0:
            raise ValueError(f'time_epsilon_sec 必须大于 0: {self.time_epsilon_sec}')


@dataclass
class SelectionContext:
    """单次目标选择调用上下文。"""

    player_coord: WorldCoord
    goal: CollectionGoal
    current_target_id: Optional[str] = None
    excluded_node_ids: Set[str] = field(default_factory=set)
    penalized_node_ids: Dict[str, float] = field(default_factory=dict)
    max_radius: Optional[float] = None
    now_ts: Optional[float] = None
    limit: Optional[int] = None


class TargetSelector:
    """Tier-1 动态目标选择器（零网格寻路依赖，纯收益-成本启发式评估）。"""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        waypoint_graph: Optional[WaypointGraph] = None,
        policy: Optional[TargetSelectionPolicy] = None,
    ) -> None:
        self._resource_manager: Optional[ResourceManager] = resource_manager
        self._waypoint_graph: Optional[WaypointGraph] = waypoint_graph
        self._policy: TargetSelectionPolicy = policy or TargetSelectionPolicy()

    @property
    def policy(self) -> TargetSelectionPolicy:
        return self._policy

    def _fetch_candidate_nodes(
        self,
        context: SelectionContext,
        pending_materials: Sequence[str],
    ) -> List[ResourceNode]:
        if self._resource_manager is None:
            return []

        goal = context.goal
        allowed = goal.allowed_regions
        if allowed is not None:
            nodes: List[ResourceNode] = []
            for reg_id in sorted(allowed):
                same_region = (reg_id == context.player_coord.region_id)
                nodes.extend(
                    self._resource_manager.query_available_nodes(
                        material_types=pending_materials,
                        region_id=reg_id,
                        center=context.player_coord if (same_region and context.max_radius is not None) else None,
                        max_radius=context.max_radius if same_region else None,
                        min_confidence=goal.min_confidence,
                        now_ts=context.now_ts,
                    )
                )
            return nodes

        # 未限制区域时：若允许传送则查全库可用点，否则仅查当前区域
        if goal.allow_teleport and self._waypoint_graph is not None:
            return self._resource_manager.query_available_nodes(
                material_types=pending_materials,
                region_id=None,
                min_confidence=goal.min_confidence,
                now_ts=context.now_ts,
            )
        return self._resource_manager.query_available_nodes(
            material_types=pending_materials,
            region_id=context.player_coord.region_id,
            center=context.player_coord if context.max_radius is not None else None,
            max_radius=context.max_radius,
            min_confidence=goal.min_confidence,
            now_ts=context.now_ts,
        )

    def _estimate_travel_time(
        self,
        player_coord: WorldCoord,
        node: ResourceNode,
        allow_teleport: bool,
    ) -> tuple[float, Optional[str]]:
        speed = self._policy.move_speed_world_per_sec
        if player_coord.region_id == node.region_id:
            direct_dist = world_distance(player_coord, node.coord)
            best_time = direct_dist / speed
        else:
            best_time = math.inf

        best_tp_id: Optional[str] = None
        if allow_teleport and self._waypoint_graph is not None:
            nearest_tp = self._waypoint_graph.find_nearest_teleport(node.coord)
            if nearest_tp is not None:
                tp_node, tp_dist = nearest_tp
                tp_time = self._policy.teleport_overhead_sec + (tp_dist / speed)
                if tp_time < best_time:
                    best_time = tp_time
                    best_tp_id = tp_node.waypoint_id

        return best_time, best_tp_id

    def select_targets(
        self,
        context: SelectionContext,
        candidate_nodes: Optional[Sequence[ResourceNode]] = None,
    ) -> List[TargetCandidate]:
        """评估并按综合收益分降序返回候选采集目标列表。"""
        goal = context.goal
        pending = goal.pending_materials()
        if not pending:
            return []
        pending_set = set(pending)

        nodes = (
            list(candidate_nodes)
            if candidate_nodes is not None
            else self._fetch_candidate_nodes(context, pending)
        )
        if not nodes:
            return []

        policy = self._policy
        scored: List[TargetCandidate] = []
        for node in nodes:
            if node.material_type not in pending_set:
                continue
            if node.status != ResourceStatus.AVAILABLE:
                continue
            if node.node_id in context.excluded_node_ids:
                continue
            if goal.allowed_regions is not None and node.region_id not in goal.allowed_regions:
                continue
            if float(node.confidence) < float(goal.min_confidence):
                continue
            if (
                context.max_radius is not None
                and node.region_id == context.player_coord.region_id
                and world_distance(context.player_coord, node.coord) > float(context.max_radius)
            ):
                continue

            est_travel_s, via_tp_id = self._estimate_travel_time(
                player_coord=context.player_coord,
                node=node,
                allow_teleport=goal.allow_teleport,
            )
            if not math.isfinite(est_travel_s):
                continue

            remaining_quota = goal.remaining_for(node.material_type)
            if remaining_quota <= 0:
                continue
            effective_yield = min(max(1, node.expected_yield), remaining_quota)
            urgency_ratio = goal.remaining_ratio(node.material_type)
            urgency_weight = max(1e-6, urgency_ratio ** policy.urgency_exponent)
            conf_clamped = max(0.05, min(1.0, float(node.confidence)))
            confidence_factor = conf_clamped ** policy.confidence_weight

            denom = (
                est_travel_s * policy.time_cost_weight
                + policy.default_collect_sec
                + policy.time_epsilon_sec
            )
            score = (float(effective_yield) * urgency_weight * confidence_factor) / denom

            reason_parts = [
                f'yield={effective_yield}',
                f'urgency={urgency_weight:.3f}',
                f'conf={conf_clamped:.2f}',
                f'travel={est_travel_s:.1f}s',
                f'via_tp={via_tp_id}' if via_tp_id else 'direct',
            ]

            if context.current_target_id and node.node_id == context.current_target_id:
                score *= (1.0 + policy.hysteresis_bonus_ratio)
                reason_parts.append(f'hysteresis=+{policy.hysteresis_bonus_ratio:.0%}')

            if node.node_id in context.penalized_node_ids:
                penalty = max(0.0, float(context.penalized_node_ids[node.node_id]))
                if penalty > 0.0:
                    score /= (1.0 + penalty)
                    reason_parts.append(f'penalty={penalty:.2f}')

            scored.append(
                TargetCandidate(
                    node_id=node.node_id,
                    coord=node.coord,
                    material_type=node.material_type,
                    expected_yield=effective_yield,
                    est_travel_s=est_travel_s,
                    est_collect_s=policy.default_collect_sec,
                    terrain_risk=0.0,
                    score=score,
                    via_teleport_id=via_tp_id,
                    reason=', '.join(reason_parts),
                )
            )

        scored.sort(key=lambda c: (-c.score, c.est_travel_s, c.node_id))
        if context.limit is not None and context.limit >= 0:
            return scored[: int(context.limit)]
        return scored

    def select_best_target(
        self,
        context: SelectionContext,
        candidate_nodes: Optional[Sequence[ResourceNode]] = None,
    ) -> Optional[TargetCandidate]:
        """返回评分最高的首选目标，若无可用目标或全部达标则返回 None。"""
        ranked = self.select_targets(context, candidate_nodes=candidate_nodes)
        return ranked[0] if ranked else None
