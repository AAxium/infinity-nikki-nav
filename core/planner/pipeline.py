"""双层动态路线规划统一门面（零 OK-script 依赖，严禁耦合固定路线）。

协调流程：
  1. 目标配额完成检测（达标即安全返回空计划）
  2. DynamicReplanner 事件/偏航/障碍触发判定与分级（NONE / PATH_ONLY / FULL_RESELECT）
  3. Tier-1 TargetSelector 输出收益-成本降序 Top-K 候选点
  4. Tier-2 TerrainPathfinder 逐一寻路验证；若高分候选不可达则自动顺位降级尝试次优目标
  5. 实际重规划自动落库至 NavDatabase.replan_events（若已注入数据库）
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Dict, List, Optional, Set
import uuid

from core.contracts import PlannedPath, ResourceNode, TargetCandidate, WorldCoord
from core.mapping.region import RegionRegistry
from core.mapping.terrain import DynamicObstacle, TerrainMap
from core.mapping.waypoints import WaypointGraph
from core.planner.pathfinder import PathPlanResult, PathfinderConfig, TerrainPathfinder
from core.planner.replanner import (
    DynamicReplanner,
    ReplanConfig,
    ReplanContext,
    ReplanDecision,
    ReplanTrigger,
)
from core.planner.target_selector import (
    CollectionGoal,
    SelectionContext,
    TargetSelectionPolicy,
    TargetSelector,
)
from core.resource.manager import ResourceManager
from core.storage.db import NavDatabase


@dataclass
class DynamicPlanResult:
    """DynamicPlanner 统一端到端规划结果。"""

    has_plan: bool
    goal_completed: bool
    selected_target: Optional[TargetCandidate] = None
    planned_path: Optional[PlannedPath] = None
    path_result: Optional[PathPlanResult] = None
    replan_decision: ReplanDecision = field(
        default_factory=lambda: ReplanDecision(should_replan=False, replan_scope='NONE')
    )
    total_planning_ms: float = 0.0
    evaluated_candidates_count: int = 0
    skipped_unreachable_ids: List[str] = field(default_factory=list)


def _merge_waypoint_graphs(
    base: Optional[WaypointGraph],
    graphs: Dict[str, WaypointGraph],
) -> Optional[WaypointGraph]:
    """合并多区域 WaypointGraph 供 TargetSelector 跨区评估；若仅有一个图则直接零拷贝复用。"""
    sources: List[WaypointGraph] = []
    if base is not None:
        sources.append(base)
    for g in graphs.values():
        if g is not None and g not in sources:
            sources.append(g)
    if not sources:
        return None
    if len(sources) == 1:
        return sources[0]
    merged = WaypointGraph()
    for g in sources:
        for node in g.list_nodes(only_unlocked=False):
            merged.add_node(node, overwrite=True)
    for g in sources:
        for edge in g.list_edges():
            if merged.get_node(edge.src_id) is not None and merged.get_node(edge.dst_id) is not None:
                try:
                    merged.add_edge(edge)
                except ValueError:
                    pass
    return merged


class DynamicPlanner:
    """协调 Tier-1 选点、Tier-2 加权 A* 寻路与事件驱动重规划的统一门面。"""

    def __init__(
        self,
        region_registry: RegionRegistry,
        terrain_maps: Dict[str, TerrainMap],
        waypoint_graph: Optional[WaypointGraph] = None,
        resource_manager: Optional[ResourceManager] = None,
        target_selector: Optional[TargetSelector] = None,
        pathfinders: Optional[Dict[str, TerrainPathfinder]] = None,
        replanner: Optional[DynamicReplanner] = None,
        db: Optional[NavDatabase] = None,
        selection_policy: Optional[TargetSelectionPolicy] = None,
        pathfinder_config: Optional[PathfinderConfig] = None,
        replan_config: Optional[ReplanConfig] = None,
        max_candidates_to_try: int = 10,
        waypoint_graphs: Optional[Dict[str, WaypointGraph]] = None,
    ) -> None:
        self._region_registry: RegionRegistry = region_registry
        self._terrain_maps: Dict[str, TerrainMap] = dict(terrain_maps)
        self._waypoint_graphs: Dict[str, WaypointGraph] = {
            str(rid): wg for rid, wg in (waypoint_graphs or {}).items() if wg is not None
        }
        self._waypoint_graph: Optional[WaypointGraph] = _merge_waypoint_graphs(
            waypoint_graph, self._waypoint_graphs
        )
        self._resource_manager: Optional[ResourceManager] = resource_manager
        self._db: Optional[NavDatabase] = db or (
            resource_manager.db if resource_manager is not None else None
        )
        self._target_selector: TargetSelector = target_selector or TargetSelector(
            resource_manager=resource_manager,
            waypoint_graph=self._waypoint_graph,
            policy=selection_policy,
        )
        self._pathfinder_config: PathfinderConfig = pathfinder_config or PathfinderConfig()
        self._pathfinders: Dict[str, TerrainPathfinder] = dict(pathfinders or {})
        for reg_id, tmap in self._terrain_maps.items():
            if reg_id not in self._pathfinders:
                reg_wg = self._waypoint_graphs.get(reg_id, waypoint_graph)
                self._pathfinders[reg_id] = TerrainPathfinder(
                    terrain_map=tmap,
                    waypoint_graph=reg_wg,
                    config=self._pathfinder_config,
                )
        self._replanner: DynamicReplanner = replanner or DynamicReplanner(
            resource_manager=resource_manager,
            db=self._db,
            config=replan_config,
        )
        self._max_candidates_to_try: int = max(1, int(max_candidates_to_try))

    @property
    def replanner(self) -> DynamicReplanner:
        return self._replanner

    @property
    def target_selector(self) -> TargetSelector:
        return self._target_selector

    @property
    def resource_manager(self) -> Optional[ResourceManager]:
        return self._resource_manager

    @property
    def waypoint_graphs(self) -> Dict[str, WaypointGraph]:
        return dict(self._waypoint_graphs)

    def get_waypoint_graph(self, region_id: str) -> Optional[WaypointGraph]:
        return self._waypoint_graphs.get(region_id, self._waypoint_graph)

    def get_pathfinder(self, region_id: str) -> Optional[TerrainPathfinder]:
        return self._pathfinders.get(region_id)

    def plan_next(
        self,
        player_coord: WorldCoord,
        goal: CollectionGoal,
        *,
        current_target: Optional[TargetCandidate] = None,
        current_path: Optional[PlannedPath] = None,
        trigger: Optional[ReplanTrigger] = None,
        discovered_node: Optional[ResourceNode] = None,
        new_obstacle: Optional[DynamicObstacle] = None,
        unavailable_reason: str = 'target_unavailable',
        excluded_node_ids: Optional[Set[str]] = None,
        penalized_node_ids: Optional[Dict[str, float]] = None,
        max_radius: Optional[float] = None,
        now_ts: Optional[float] = None,
        last_replan_ts: float = 0.0,
    ) -> DynamicPlanResult:
        """执行完整双层规划闭环：配额校验 -> 重规划触发判定 -> L1 选点 -> L2 寻路与不可达顺位降级。"""
        t0 = time.perf_counter()
        ts = float(time.time() if now_ts is None else now_ts)
        region_id = player_coord.region_id
        active_tmap = self._terrain_maps.get(region_id)
        if active_tmap is None and new_obstacle is not None:
            active_tmap = self._terrain_maps.get(new_obstacle.region_id)

        # 1. 目标配额全部达标直接返回
        if goal.is_completed():
            return DynamicPlanResult(
                has_plan=False,
                goal_completed=True,
                replan_decision=ReplanDecision(
                    should_replan=False,
                    replan_scope='NONE',
                    trigger=trigger,
                    reason='goal_completed',
                ),
                total_planning_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # 2. 重规划触发判定
        old_target_id = current_target.node_id if current_target is not None else None
        if current_target is not None or trigger is not None:
            rctx = ReplanContext(
                player_coord=player_coord,
                region_id=region_id,
                goal=goal,
                current_target=current_target,
                current_path=current_path,
                last_replan_ts=last_replan_ts,
                now_ts=ts,
            )
            decision = self._replanner.evaluate_trigger(
                rctx,
                trigger=trigger,
                discovered_node=discovered_node,
                new_obstacle=new_obstacle,
                terrain_map=active_tmap,
                unavailable_reason=unavailable_reason,
            )
            if not decision.should_replan and current_target is not None and current_path is not None:
                return DynamicPlanResult(
                    has_plan=True,
                    goal_completed=False,
                    selected_target=current_target,
                    planned_path=current_path,
                    replan_decision=decision,
                    total_planning_ms=(time.perf_counter() - t0) * 1000.0,
                    evaluated_candidates_count=0,
                )
        else:
            decision = ReplanDecision(
                should_replan=True,
                replan_scope='FULL_RESELECT',
                trigger=None,
                reason='initial_plan',
            )

        # 3. PATH_ONLY 作用域（例如 OFF_ROUTE）：锁定原目标仅重算 L2 步行路径（禁止触发未实现传送导致原地脱轨）
        if decision.replan_scope == 'PATH_ONLY' and current_target is not None:
            pf = self.get_pathfinder(current_target.coord.region_id)
            if pf is not None:
                path_res = pf.plan_path(
                    player_coord,
                    current_target.coord,
                    allow_teleport=False,
                    preferred_teleport_id=None,
                    now_monotonic=ts,
                )
                if path_res.reachable:
                    plan_id = f'plan_{uuid.uuid4().hex[:8]}'
                    planned = path_res.to_planned_path(
                        plan_id=plan_id,
                        target_node_id=current_target.node_id,
                        replan_reason=decision.reason,
                        created_at_monotonic=ts,
                    )
                    self._replanner.record_replan_event(
                        region_id=region_id,
                        decision=decision,
                        old_target_id=old_target_id,
                        new_target_id=current_target.node_id,
                        timestamp=ts,
                        extra_details={'mode': path_res.mode},
                    )
                    return DynamicPlanResult(
                        has_plan=True,
                        goal_completed=False,
                        selected_target=current_target,
                        planned_path=planned,
                        path_result=path_res,
                        replan_decision=decision,
                        total_planning_ms=(time.perf_counter() - t0) * 1000.0,
                        evaluated_candidates_count=1,
                    )
            # 若原目标已突然不可达，自动升级为 FULL_RESELECT 并排除该目标
            excluded_fallback = set(excluded_node_ids or ())
            excluded_fallback.add(current_target.node_id)
            excluded_node_ids = excluded_fallback

        # 4. FULL_RESELECT：L1 选点 -> L2 逐一寻路与不可达自动顺位降级
        excluded: Set[str] = set(excluded_node_ids or ())
        if decision.excluded_node_id:
            excluded.add(decision.excluded_node_id)

        penalized: Dict[str, float] = dict(penalized_node_ids or {})
        if decision.penalized_node_id:
            penalized[decision.penalized_node_id] = (
                penalized.get(decision.penalized_node_id, 0.0)
                + self._replanner.config.blocked_target_penalty
            )

        # 仅在非目标变更类事件时保留滞回目标 ID，避免阻挡/采集后滞回干扰切换
        hysteresis_id = (
            old_target_id
            if (old_target_id and old_target_id not in excluded)
            else None
        )
        sel_ctx = SelectionContext(
            player_coord=player_coord,
            goal=goal,
            current_target_id=hysteresis_id,
            excluded_node_ids=excluded,
            penalized_node_ids=penalized,
            max_radius=max_radius,
            now_ts=ts,
            limit=self._max_candidates_to_try,
        )
        candidates = self._target_selector.select_targets(sel_ctx)

        evaluated = 0
        skipped_unreachable: List[str] = []
        for cand in candidates:
            evaluated += 1
            pf = self.get_pathfinder(cand.coord.region_id)
            if pf is None:
                skipped_unreachable.append(cand.node_id)
                continue
            path_res = pf.plan_path(
                player_coord,
                cand.coord,
                allow_teleport=goal.allow_teleport,
                preferred_teleport_id=cand.via_teleport_id,
                now_monotonic=ts,
            )
            if not path_res.reachable:
                skipped_unreachable.append(cand.node_id)
                continue

            plan_id = f'plan_{uuid.uuid4().hex[:8]}'
            planned = path_res.to_planned_path(
                plan_id=plan_id,
                target_node_id=cand.node_id,
                replan_reason=decision.reason,
                created_at_monotonic=ts,
            )
            if decision.trigger is not None:
                self._replanner.record_replan_event(
                    region_id=region_id,
                    decision=decision,
                    old_target_id=old_target_id,
                    new_target_id=cand.node_id,
                    timestamp=ts,
                    extra_details={
                        'mode': path_res.mode,
                        'skipped_unreachable': skipped_unreachable,
                    },
                )
            return DynamicPlanResult(
                has_plan=True,
                goal_completed=False,
                selected_target=cand,
                planned_path=planned,
                path_result=path_res,
                replan_decision=decision,
                total_planning_ms=(time.perf_counter() - t0) * 1000.0,
                evaluated_candidates_count=evaluated,
                skipped_unreachable_ids=skipped_unreachable,
            )

        # 所有候选点均不可达或无可用点位
        if decision.trigger is not None:
            self._replanner.record_replan_event(
                region_id=region_id,
                decision=decision,
                old_target_id=old_target_id,
                new_target_id=None,
                timestamp=ts,
                extra_details={'skipped_unreachable': skipped_unreachable},
            )
        return DynamicPlanResult(
            has_plan=False,
            goal_completed=False,
            selected_target=None,
            planned_path=None,
            path_result=None,
            replan_decision=decision,
            total_planning_ms=(time.perf_counter() - t0) * 1000.0,
            evaluated_candidates_count=evaluated,
            skipped_unreachable_ids=skipped_unreachable,
        )
