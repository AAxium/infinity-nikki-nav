"""P3-02 单元测试：Tier-2 地形加权 A* 寻路、防穿角、动态避障、传送混合路由与视线平滑。"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

from core.contracts import WorldCoord
from core.mapping import (
    CoordinateTransform,
    DynamicObstacle,
    RegionDescriptor,
    TerrainMap,
    TerrainType,
    WaypointGraph,
    WaypointNode,
    WorldBounds,
)
from core.planner import (
    PathfinderConfig,
    TerrainPathfinder,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_region(size: float = 200.0, region_id: str = 'r1') -> RegionDescriptor:
    return RegionDescriptor(
        region_id=region_id,
        name='寻路测试区',
        base_map_path='',
        image_size=(int(size), int(size)),
        bounds=WorldBounds(0.0, 0.0, size, size),
        transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
    )


class P302PurityAstTest(unittest.TestCase):
    """AST 门禁：确保 core/ 全包零禁用依赖。"""

    def test_core_zero_forbidden_imports(self) -> None:
        core_dir = REPO_ROOT / 'core'
        violations = []
        for py_file in sorted(core_dir.rglob('*.py')):
            tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split('.')[0]
                        if root in FORBIDDEN_ROOTS:
                            violations.append((str(py_file.relative_to(REPO_ROOT)), alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root = node.module.split('.')[0]
                    if root in FORBIDDEN_ROOTS:
                        violations.append((str(py_file.relative_to(REPO_ROOT)), node.module))
        self.assertEqual(violations, [], f'core/ 存在禁用导入: {violations}')


class TerrainPathfinderTest(unittest.TestCase):
    """加权 A* 地形偏好、防穿角、动态避障、传送混合路由与 LOS 平滑测试。"""

    def test_cliff_avoidance_and_no_corner_cutting(self) -> None:
        region = _make_region(100.0)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
        # 构造从 y=0..7 的竖墙，以及 y=8..9 的交错悬崖，使得 (5,7)-(6,8) 形成只能斜穿的缝隙
        tmap.set_rect_terrain(5, 0, 5, 7, TerrainType.CLIFF_IMPASSABLE)
        tmap.set_rect_terrain(6, 8, 6, 9, TerrainType.CLIFF_IMPASSABLE)
        # 仅在 y=9, x=5 留出合法绕行出口，再把 (6,9) 也封住 -> 此时完全被斜缝隔断
        pf = TerrainPathfinder(tmap, config=PathfinderConfig(prevent_corner_cutting=True))
        res_blocked = pf.plan_walk_path(WorldCoord('r1', 15.0, 45.0), WorldCoord('r1', 85.0, 45.0))
        self.assertFalse(res_blocked.reachable)
        self.assertEqual(res_blocked.mode, 'UNREACHABLE')

        # 打开 (6, 9) 后留出唯一非穿角通道 -> 应成功绕行且任意相邻格步进不穿角
        tmap.set_cell_terrain(6, 9, TerrainType.ROAD)
        res_ok = pf.plan_walk_path(WorldCoord('r1', 15.0, 45.0), WorldCoord('r1', 85.0, 45.0))
        self.assertTrue(res_ok.reachable)
        self.assertEqual(res_ok.mode, 'WALK')
        for (x0, y0), (x1, y1) in zip(res_ok.raw_grid_path, res_ok.raw_grid_path[1:]):
            self.assertTrue(tmap.is_grid_passable(x1, y1))
            if x0 != x1 and y0 != y1:
                self.assertTrue(tmap.is_grid_passable(x1, y0), '发生斜向穿角')
                self.assertTrue(tmap.is_grid_passable(x0, y1), '发生斜向穿角')

    def test_weighted_astar_prefers_road_over_shallow_water(self) -> None:
        region = _make_region(120.0)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
        # 在直线通道 y=5..6, x=2..9 铺设高代价浅水 (2.2)，上方 y=4 为平坦道路 (1.0)
        tmap.set_rect_terrain(2, 5, 9, 6, TerrainType.SHALLOW_WATER)

        pf = TerrainPathfinder(tmap, config=PathfinderConfig(enable_los_smoothing=True))
        res = pf.plan_walk_path(WorldCoord('r1', 5.0, 55.0), WorldCoord('r1', 115.0, 55.0))
        self.assertTrue(res.reachable)
        # 路径应绕开浅水区走道路，栅格路径中不应落入浅水
        water_hits = [
            cell for cell in res.raw_grid_path
            if tmap.get_cell_terrain(cell[0], cell[1]) == TerrainType.SHALLOW_WATER
        ]
        self.assertEqual(water_hits, [], f'加权 A* 未绕开浅水区: {water_hits}')
        # 平滑后也应保留绕行拐点（> 2 个航点）
        self.assertGreater(len(res.waypoints), 2)

    def test_dynamic_obstacle_reroute_and_unreachable_guard(self) -> None:
        region = _make_region(100.0)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
        pf = TerrainPathfinder(tmap)
        start = WorldCoord('r1', 15.0, 55.0)
        goal = WorldCoord('r1', 85.0, 55.0)

        # 初始直达畅通
        res_direct = pf.plan_walk_path(start, goal, now_monotonic=100.0)
        self.assertTrue(res_direct.reachable)
        self.assertEqual(len(res_direct.waypoints), 2)

        # 中途插入硬阻断动态障碍 -> 自动绕行
        tmap.add_dynamic_obstacle(
            DynamicObstacle(
                obstacle_id='obs_mid',
                region_id='r1',
                center=WorldCoord('r1', 55.0, 55.0),
                radius_world=14.0,
                is_hard_block=True,
                reason='blocked',
                created_at=100.0,
                expires_at=500.0,
            )
        )
        res_detour = pf.plan_walk_path(start, goal, now_monotonic=110.0)
        self.assertTrue(res_detour.reachable)
        self.assertGreater(res_detour.total_cost, res_direct.total_cost)
        for wp in res_detour.waypoints:
            self.assertTrue(tmap.is_passable(wp, now_monotonic=110.0))

        # 用悬崖完全包围终点 -> 安全返回 UNREACHABLE，不死循环
        tmap.set_rect_terrain(7, 4, 9, 6, TerrainType.CLIFF_IMPASSABLE)
        tmap.set_cell_terrain(8, 5, TerrainType.ROAD)  # 终点自身可通行但被四面悬崖围死
        res_trapped = pf.plan_walk_path(start, goal, now_monotonic=110.0)
        self.assertFalse(res_trapped.reachable)
        self.assertEqual(res_trapped.mode, 'UNREACHABLE')
        self.assertEqual(res_trapped.failure_reason, 'NO_PATH_FOUND')

        # 测试最大扩展节点预算保护
        pf_tiny = TerrainPathfinder(tmap, config=PathfinderConfig(max_expansions=3))
        res_budget = pf_tiny.plan_walk_path(start, goal, now_monotonic=110.0)
        self.assertFalse(res_budget.reachable)
        self.assertEqual(res_budget.failure_reason, 'MAX_EXPANSIONS_EXCEEDED')

    def test_hybrid_teleport_routing_and_fallbacks(self) -> None:
        region = _make_region(600.0)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
        wp_graph = WaypointGraph()

        start = WorldCoord('r1', 25.0, 25.0)
        goal = WorldCoord('r1', 505.0, 25.0)  # 直线距离 480 -> 步行 40s (speed=12)

        # 情况 1：终点旁存在已解锁传送点（距终点 60 -> 传送 4s + 步行 5s = 9s < 40s）
        tp_unlocked = WaypointNode(
            waypoint_id='r1:tp_near_goal',
            name='近目标流转之柱',
            region_id='r1',
            coord=WorldCoord('r1', 445.0, 25.0),
            kind='teleport_pillar',
            unlocked=True,
            teleport_cost_sec=4.0,
        )
        wp_graph.add_node(tp_unlocked)

        pf = TerrainPathfinder(tmap, waypoint_graph=wp_graph, config=PathfinderConfig(move_speed_world_per_sec=12.0))
        res_tp = pf.plan_path(start, goal, allow_teleport=True)
        self.assertTrue(res_tp.reachable)
        self.assertEqual(res_tp.mode, 'TELEPORT_THEN_WALK')
        self.assertEqual(res_tp.teleport_node_id, 'r1:tp_near_goal')
        self.assertLess(res_tp.estimated_time_sec, 12.0)

        # 情况 2：传送点被悬崖与终点隔断 -> 自动回退至 WALK
        tmap.set_rect_terrain(46, 0, 46, 59, TerrainType.CLIFF_IMPASSABLE)
        # 在更下方 y=55 给步行留通道不成立时会都不可达，因此把悬崖仅包住传送点四周
        tmap.set_rect_terrain(46, 0, 46, 59, TerrainType.ROAD)
        tmap.set_rect_terrain(43, 1, 45, 3, TerrainType.CLIFF_IMPASSABLE)
        tmap.set_cell_terrain(44, 2, TerrainType.ROAD)  # 传送点孤立在悬崖环内
        res_isolated = pf.plan_path(start, goal, allow_teleport=True)
        self.assertTrue(res_isolated.reachable)
        self.assertEqual(res_isolated.mode, 'WALK')
        self.assertIsNone(res_isolated.teleport_node_id)

        # 情况 3：传送点未解锁 -> 自动回退至 WALK
        tmap.set_rect_terrain(43, 1, 45, 3, TerrainType.ROAD)
        tp_unlocked.unlocked = False
        res_locked = pf.plan_path(start, goal, allow_teleport=True)
        self.assertTrue(res_locked.reachable)
        self.assertEqual(res_locked.mode, 'WALK')
        self.assertIsNone(res_locked.teleport_node_id)

    def test_los_smoothing_compresses_diagonal_staircase(self) -> None:
        region = _make_region(400.0)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
        pf = TerrainPathfinder(tmap, config=PathfinderConfig(enable_los_smoothing=True))

        start = WorldCoord('r1', 15.0, 15.0)
        goal = WorldCoord('r1', 355.0, 295.0)
        res = pf.plan_walk_path(start, goal)
        self.assertTrue(res.reachable)
        self.assertGreaterEqual(len(res.raw_grid_path), 30)
        self.assertEqual(len(res.waypoints), 2)
        self.assertTrue(tmap.is_line_of_sight_clear(res.waypoints[0], res.waypoints[1]))

        # 验证转换为全局契约 PlannedPath
        planned = res.to_planned_path(plan_id='plan_1', target_node_id='node_1')
        self.assertEqual(len(planned.waypoints), 2)
        self.assertEqual(planned.turn_count, 0)


if __name__ == '__main__':
    unittest.main()
