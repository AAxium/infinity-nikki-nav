"""Tier-2 地形加权 A* 路径规划器与视线平滑（零 OK-script 依赖，与固定路线彻底解耦）。

能力：
  1. 基于 TerrainMap 的 8 邻域地形加权 A* 栅格寻路（融合静态地形与动态软/硬障碍）
  2. 防穿角约束（prevent_corner_cutting）与最大扩展节点预算保护（严禁死循环）
  3. 基于 TerrainMap.is_line_of_sight_clear 的代价感知视线平滑（LOS String-Pulling）
  4. 步行直达（WALK）与就近已解锁传送点瞬移 + 末段 A* 步行（TELEPORT_THEN_WALK）双模式择优
"""
from __future__ import annotations

from dataclasses import dataclass, field
import heapq
import math
import time
from typing import Dict, List, Optional, Tuple

from core.contracts import PlannedPath, WorldCoord
from core.mapping.terrain import TerrainMap, _bresenham_cells
from core.mapping.waypoints import WaypointGraph, WaypointNode


@dataclass(frozen=True)
class PathfinderConfig:
    """Tier-2 地形加权 A* 寻路与视线平滑配置。"""

    move_speed_world_per_sec: float = 12.0
    diagonal_cost_factor: float = 1.41421356
    prevent_corner_cutting: bool = True
    max_expansions: int = 50000
    enable_los_smoothing: bool = True
    los_max_cost_increase_ratio: float = 1.05
    snap_goal_radius_cells: int = 0
    min_terrain_cost: float = 1.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.move_speed_world_per_sec) or self.move_speed_world_per_sec <= 0.0:
            raise ValueError(f'move_speed_world_per_sec 必须大于 0: {self.move_speed_world_per_sec}')
        if not math.isfinite(self.diagonal_cost_factor) or self.diagonal_cost_factor <= 0.0:
            raise ValueError(f'diagonal_cost_factor 必须大于 0: {self.diagonal_cost_factor}')
        if int(self.max_expansions) <= 0:
            raise ValueError(f'max_expansions 必须大于 0: {self.max_expansions}')
        if int(self.snap_goal_radius_cells) < 0:
            raise ValueError(f'snap_goal_radius_cells 不能为负: {self.snap_goal_radius_cells}')
        if not math.isfinite(self.min_terrain_cost) or self.min_terrain_cost <= 0.0:
            raise ValueError(f'min_terrain_cost 必须大于 0: {self.min_terrain_cost}')


@dataclass
class PathPlanResult:
    """Tier-2 路径规划结构化输出。"""

    reachable: bool
    mode: str                                            # 'WALK' | 'TELEPORT_THEN_WALK' | 'UNREACHABLE'
    waypoints: List[WorldCoord] = field(default_factory=list)
    raw_grid_path: List[Tuple[int, int]] = field(default_factory=list)
    teleport_node_id: Optional[str] = None
    total_cost: float = math.inf
    estimated_time_sec: float = math.inf
    expanded_nodes: int = 0
    planning_ms: float = 0.0
    failure_reason: Optional[str] = None

    def to_planned_path(
        self,
        plan_id: str,
        target_node_id: str,
        replan_reason: str = 'initial',
        created_at_monotonic: float = 0.0,
    ) -> PlannedPath:
        """转换为全局契约 core.contracts.PlannedPath。"""
        turns = max(0, len(self.waypoints) - 2)
        return PlannedPath(
            plan_id=plan_id,
            target_node_id=target_node_id,
            waypoints=tuple(self.waypoints),
            total_cost=float(self.total_cost),
            turn_count=turns,
            via_teleport_id=self.teleport_node_id,
            replan_reason=replan_reason,
            created_at_monotonic=float(created_at_monotonic),
        )


class TerrainPathfinder:
    """基于 TerrainMap 与 WaypointGraph 的 Tier-2 地形加权 A* 寻路器。"""

    _CARDINAL_DIRS: Tuple[Tuple[int, int], ...] = (
        (1, 0), (-1, 0), (0, 1), (0, -1),
    )
    _DIAGONAL_DIRS: Tuple[Tuple[int, int], ...] = (
        (1, 1), (1, -1), (-1, 1), (-1, -1),
    )

    def __init__(
        self,
        terrain_map: TerrainMap,
        waypoint_graph: Optional[WaypointGraph] = None,
        config: Optional[PathfinderConfig] = None,
    ) -> None:
        self._terrain_map: TerrainMap = terrain_map
        self._waypoint_graph: Optional[WaypointGraph] = waypoint_graph
        self._config: PathfinderConfig = config or PathfinderConfig()

    @property
    def terrain_map(self) -> TerrainMap:
        return self._terrain_map

    @property
    def config(self) -> PathfinderConfig:
        return self._config

    # ---------------- 内部辅助 ----------------

    def _cell_cost_cached(
        self,
        gx: int,
        gy: int,
        cache: Dict[Tuple[int, int], float],
        now_monotonic: Optional[float],
    ) -> float:
        key = (gx, gy)
        val = cache.get(key)
        if val is None:
            val = self._terrain_map.get_grid_cost(gx, gy, now_monotonic=now_monotonic)
            cache[key] = val
        return val

    def _find_nearest_passable_cell(
        self,
        gx: int,
        gy: int,
        max_radius: int,
        cache: Dict[Tuple[int, int], float],
        now_monotonic: Optional[float],
    ) -> Optional[Tuple[int, int]]:
        best: Optional[Tuple[int, int]] = None
        best_dist_sq = math.inf
        for r in range(1, max_radius + 1):
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    if max(abs(dx), abs(dy)) != r:
                        continue
                    nx, ny = gx + dx, gy + dy
                    if math.isfinite(self._cell_cost_cached(nx, ny, cache, now_monotonic)):
                        d2 = dx * dx + dy * dy
                        if d2 < best_dist_sq:
                            best_dist_sq = d2
                            best = (nx, ny)
            if best is not None:
                return best
        return None

    def _heuristic(self, gx: int, gy: int, goal_gx: int, goal_gy: int) -> float:
        adx = abs(gx - goal_gx)
        ady = abs(gy - goal_gy)
        diag = self._config.diagonal_cost_factor
        octile = (max(adx, ady) + (diag - 1.0) * min(adx, ady))
        return octile * self._terrain_map.cell_size_world * self._config.min_terrain_cost

    def _segment_weighted_cost(
        self,
        a: WorldCoord,
        b: WorldCoord,
        cache: Dict[Tuple[int, int], float],
        now_monotonic: Optional[float],
    ) -> float:
        gx0, gy0 = self._terrain_map.world_to_grid(a)
        gx1, gy1 = self._terrain_map.world_to_grid(b)
        cells = _bresenham_cells(gx0, gy0, gx1, gy1)
        if not cells:
            return math.inf
        costs: List[float] = []
        for cx, cy in cells:
            c = self._cell_cost_cached(cx, cy, cache, now_monotonic)
            if not math.isfinite(c):
                return math.inf
            costs.append(c)
        avg_cost = sum(costs) / float(len(costs))
        dist = math.hypot(float(b.x) - float(a.x), float(b.y) - float(a.y))
        return dist * avg_cost

    def _smooth_waypoints(
        self,
        raw_waypoints: List[WorldCoord],
        cache: Dict[Tuple[int, int], float],
        now_monotonic: Optional[float],
    ) -> List[WorldCoord]:
        n = len(raw_waypoints)
        if n <= 2 or not self._config.enable_los_smoothing:
            return list(raw_waypoints)

        # 预计算原始路径的地形加权累计代价，防止拉直时切入高代价浅水区
        cum_cost: List[float] = [0.0] * n
        for idx in range(1, n):
            seg_c = self._segment_weighted_cost(
                raw_waypoints[idx - 1],
                raw_waypoints[idx],
                cache,
                now_monotonic,
            )
            if not math.isfinite(seg_c):
                seg_c = math.hypot(
                    raw_waypoints[idx].x - raw_waypoints[idx - 1].x,
                    raw_waypoints[idx].y - raw_waypoints[idx - 1].y,
                )
            cum_cost[idx] = cum_cost[idx - 1] + seg_c

        ratio_limit = float(self._config.los_max_cost_increase_ratio)
        smoothed: List[WorldCoord] = [raw_waypoints[0]]
        anchor = 0
        while anchor < n - 1:
            chosen = anchor + 1
            for probe in range(n - 1, anchor + 1, -1):
                if not self._terrain_map.is_line_of_sight_clear(
                    raw_waypoints[anchor],
                    raw_waypoints[probe],
                    now_monotonic=now_monotonic,
                    prevent_corner_cutting=self._config.prevent_corner_cutting,
                ):
                    continue
                direct_cost = self._segment_weighted_cost(
                    raw_waypoints[anchor],
                    raw_waypoints[probe],
                    cache,
                    now_monotonic,
                )
                sub_path_cost = cum_cost[probe] - cum_cost[anchor]
                if math.isfinite(direct_cost) and direct_cost <= (sub_path_cost * ratio_limit + 1e-6):
                    chosen = probe
                    break
            smoothed.append(raw_waypoints[chosen])
            anchor = chosen
        return smoothed

    # ---------------- 栅格 A* 核心搜索 ----------------

    def find_grid_path(
        self,
        start_cell: Tuple[int, int],
        goal_cell: Tuple[int, int],
        now_monotonic: Optional[float] = None,
        cost_cache: Optional[Dict[Tuple[int, int], float]] = None,
        *,
        start_world: Optional[WorldCoord] = None,
        goal_world: Optional[WorldCoord] = None,
    ) -> Tuple[List[Tuple[int, int]], float, int, Optional[str]]:
        """在 TerrainMap 栅格上执行 8 邻域地形加权 A* 搜索。"""
        cache: Dict[Tuple[int, int], float] = cost_cache if cost_cache is not None else {}
        sx, sy = int(start_cell[0]), int(start_cell[1])
        gx, gy = int(goal_cell[0]), int(goal_cell[1])

        start_c = self._cell_cost_cached(sx, sy, cache, now_monotonic)
        if not math.isfinite(start_c):
            return [], math.inf, 0, 'START_IMPASSABLE'

        goal_c = self._cell_cost_cached(gx, gy, cache, now_monotonic)
        if not math.isfinite(goal_c):
            if self._config.snap_goal_radius_cells > 0:
                snapped = self._find_nearest_passable_cell(
                    gx, gy, self._config.snap_goal_radius_cells, cache, now_monotonic
                )
                if snapped is None:
                    return [], math.inf, 0, 'GOAL_IMPASSABLE'
                gx, gy = snapped
                goal_world = None
            else:
                return [], math.inf, 0, 'GOAL_IMPASSABLE'

        # 小型硬障碍可能位于两个可通行格心之间。仅在存在活动硬障碍时
        # 检查候选边，首尾沿用精确坐标，与输出的折线和视线平滑保持一致。
        blocks = [obs for obs in self._terrain_map.list_dynamic_obstacles(now_monotonic)
                  if obs.is_hard_block]
        if (sx, sy) == (gx, gy):
            if start_world and goal_world and any(
                obs.intersects_segment(start_world, goal_world) for obs in blocks
            ):
                return [], math.inf, 1, 'NO_PATH_FOUND'
            return [(sx, sy)], 0.0, 1, None

        cell_size = self._terrain_map.cell_size_world
        diag_factor = self._config.diagonal_cost_factor
        prevent_cc = self._config.prevent_corner_cutting
        max_exp = self._config.max_expansions

        # 优先队列元素: (f_score, g_score, x, y)
        open_heap: List[Tuple[float, float, int, int]] = []
        heapq.heappush(open_heap, (self._heuristic(sx, sy, gx, gy), 0.0, sx, sy))
        g_score: Dict[Tuple[int, int], float] = {(sx, sy): 0.0}
        came_from: Dict[Tuple[int, int], Tuple[int, int]] = {}
        closed: set[Tuple[int, int]] = set()
        expanded = 0

        neighbors_spec: Tuple[Tuple[int, int, float, bool], ...] = (
            (1, 0, 1.0, False),
            (-1, 0, 1.0, False),
            (0, 1, 1.0, False),
            (0, -1, 1.0, False),
            (1, 1, diag_factor, True),
            (1, -1, diag_factor, True),
            (-1, 1, diag_factor, True),
            (-1, -1, diag_factor, True),
        )

        while open_heap:
            _, curr_g, cx, cy = heapq.heappop(open_heap)
            curr = (cx, cy)
            if curr in closed:
                continue
            closed.add(curr)
            expanded += 1

            if curr == (gx, gy):
                path: List[Tuple[int, int]] = [curr]
                while curr in came_from:
                    curr = came_from[curr]
                    path.append(curr)
                path.reverse()
                return path, curr_g, expanded, None

            if expanded >= max_exp:
                return [], math.inf, expanded, 'MAX_EXPANSIONS_EXCEEDED'

            curr_cell_cost = self._cell_cost_cached(cx, cy, cache, now_monotonic)
            if blocks:
                edge_start = start_world if curr == start_cell and start_world else self._terrain_map.grid_to_world(cx, cy)
            for dx, dy, step_mult, is_diag in neighbors_spec:
                nx, ny = cx + dx, cy + dy
                nxt = (nx, ny)
                if nxt in closed:
                    continue
                nxt_cell_cost = self._cell_cost_cached(nx, ny, cache, now_monotonic)
                if not math.isfinite(nxt_cell_cost):
                    continue
                if is_diag and prevent_cc:
                    c1 = self._cell_cost_cached(cx + dx, cy, cache, now_monotonic)
                    c2 = self._cell_cost_cached(cx, cy + dy, cache, now_monotonic)
                    if not (math.isfinite(c1) and math.isfinite(c2)):
                        continue

                step_cost = (step_mult * cell_size) * 0.5 * (curr_cell_cost + nxt_cell_cost)
                tentative_g = curr_g + step_cost
                prev_g = g_score.get(nxt)
                if prev_g is None or tentative_g < prev_g:
                    if blocks:
                        edge_end = goal_world if nxt == goal_cell and goal_world else self._terrain_map.grid_to_world(nx, ny)
                        if any(obs.intersects_segment(edge_start, edge_end) for obs in blocks):
                            continue
                    g_score[nxt] = tentative_g
                    came_from[nxt] = curr
                    f = tentative_g + self._heuristic(nx, ny, gx, gy)
                    heapq.heappush(open_heap, (f, tentative_g, nx, ny))

        return [], math.inf, expanded, 'NO_PATH_FOUND'

    # ---------------- 步行直达规划 ----------------

    def plan_walk_path(
        self,
        start: WorldCoord,
        goal: WorldCoord,
        now_monotonic: Optional[float] = None,
    ) -> PathPlanResult:
        """规划从 start 到 goal 的纯步行加权 A* 路径并执行视线平滑。"""
        t0 = time.perf_counter()
        if start.region_id != self._terrain_map.region_id or goal.region_id != self._terrain_map.region_id:
            return PathPlanResult(
                reachable=False,
                mode='UNREACHABLE',
                planning_ms=(time.perf_counter() - t0) * 1000.0,
                failure_reason='REGION_MISMATCH',
            )
        if not self._terrain_map.is_passable(start, now_monotonic=now_monotonic):
            return PathPlanResult(
                reachable=False,
                mode='UNREACHABLE',
                planning_ms=(time.perf_counter() - t0) * 1000.0,
                failure_reason='START_IMPASSABLE',
            )
        goal_passable = self._terrain_map.is_passable(goal, now_monotonic=now_monotonic)
        if self._config.snap_goal_radius_cells == 0 and not goal_passable:
            return PathPlanResult(
                reachable=False,
                mode='UNREACHABLE',
                planning_ms=(time.perf_counter() - t0) * 1000.0,
                failure_reason='GOAL_IMPASSABLE',
            )

        start_cell = self._terrain_map.world_to_grid(start)
        goal_cell = self._terrain_map.world_to_grid(goal)
        cost_cache: Dict[Tuple[int, int], float] = {}
        grid_path, total_cost, expanded, err = self.find_grid_path(
            start_cell,
            goal_cell,
            now_monotonic=now_monotonic,
            cost_cache=cost_cache,
            start_world=start,
            goal_world=goal if goal_passable else None,
        )
        if err is not None or not grid_path:
            return PathPlanResult(
                reachable=False,
                mode='UNREACHABLE',
                expanded_nodes=expanded,
                planning_ms=(time.perf_counter() - t0) * 1000.0,
                failure_reason=err or 'NO_PATH_FOUND',
            )

        raw_waypoints = [self._terrain_map.grid_to_world(gx, gy) for gx, gy in grid_path]
        # 吸附到起点所在格时，不能再把被阻断的原目标追加到结果中。
        exact_goal = grid_path[-1] == goal_cell and goal_passable
        raw_waypoints[0] = start
        if exact_goal and len(raw_waypoints) == 1:
            if start.x != goal.x or start.y != goal.y:
                raw_waypoints.append(goal)
                total_cost = self._segment_weighted_cost(start, goal, cost_cache, now_monotonic)
        elif exact_goal:
            raw_waypoints[-1] = goal

        smoothed = self._smooth_waypoints(raw_waypoints, cost_cache, now_monotonic)
        est_time = total_cost / self._config.move_speed_world_per_sec
        return PathPlanResult(
            reachable=True,
            mode='WALK',
            waypoints=smoothed,
            raw_grid_path=grid_path,
            teleport_node_id=None,
            total_cost=float(total_cost),
            estimated_time_sec=float(est_time),
            expanded_nodes=expanded,
            planning_ms=(time.perf_counter() - t0) * 1000.0,
            failure_reason=None,
        )

    # ---------------- 传送点混合路由 ----------------

    def plan_path(
        self,
        start: WorldCoord,
        goal: WorldCoord,
        allow_teleport: bool = True,
        preferred_teleport_id: Optional[str] = None,
        now_monotonic: Optional[float] = None,
    ) -> PathPlanResult:
        """对比步行直达与传送+末段步行双模式，自动选择总预估耗时最低的可达方案。"""
        t0 = time.perf_counter()
        walk_res = self.plan_walk_path(start, goal, now_monotonic=now_monotonic)
        total_expanded = walk_res.expanded_nodes

        best_tp_res: Optional[PathPlanResult] = None
        if allow_teleport and self._waypoint_graph is not None:
            candidate_tps: List[WaypointNode] = []
            seen_ids: set[str] = set()
            if preferred_teleport_id:
                pref = self._waypoint_graph.get_node(preferred_teleport_id)
                if pref is not None and pref.unlocked and pref.region_id == goal.region_id:
                    candidate_tps.append(pref)
                    seen_ids.add(pref.waypoint_id)

            nearest = self._waypoint_graph.find_nearest_teleport(goal)
            if nearest is not None and nearest[0].waypoint_id not in seen_ids:
                candidate_tps.append(nearest[0])
                seen_ids.add(nearest[0].waypoint_id)

            for tp in candidate_tps:
                tp_walk = self.plan_walk_path(tp.coord, goal, now_monotonic=now_monotonic)
                total_expanded += tp_walk.expanded_nodes
                if not tp_walk.reachable:
                    continue
                tp_total_time = float(tp.teleport_cost_sec) + tp_walk.estimated_time_sec
                if best_tp_res is None or tp_total_time < best_tp_res.estimated_time_sec:
                    best_tp_res = PathPlanResult(
                        reachable=True,
                        mode='TELEPORT_THEN_WALK',
                        waypoints=tp_walk.waypoints,
                        raw_grid_path=tp_walk.raw_grid_path,
                        teleport_node_id=tp.waypoint_id,
                        total_cost=tp_walk.total_cost,
                        estimated_time_sec=tp_total_time,
                        expanded_nodes=total_expanded,
                        planning_ms=(time.perf_counter() - t0) * 1000.0,
                        failure_reason=None,
                    )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if best_tp_res is not None and (
            not walk_res.reachable or best_tp_res.estimated_time_sec < walk_res.estimated_time_sec
        ):
            best_tp_res.expanded_nodes = total_expanded
            best_tp_res.planning_ms = elapsed_ms
            return best_tp_res

        walk_res.expanded_nodes = total_expanded
        walk_res.planning_ms = elapsed_ms
        return walk_res
