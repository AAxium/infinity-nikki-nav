"""P2-02 单元测试：地形通行代价网格、运行时动态障碍与传送点拓扑路网。"""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from core.contracts import WorldCoord
from core.mapping import (
    CoordinateTransform,
    DynamicObstacle,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WaypointEdge,
    WaypointGraph,
    WaypointNode,
    WorldBounds,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_test_region(region_id: str = 'test_region') -> RegionDescriptor:
    transform = CoordinateTransform.from_linear(scale_x=1.0, scale_y=1.0, offset_x=0.0, offset_y=0.0)
    bounds = WorldBounds(min_x=0.0, min_y=0.0, max_x=100.0, max_y=100.0)
    return RegionDescriptor(
        region_id=region_id,
        name='测试区域',
        base_map_path='',
        image_size=(100, 100),
        bounds=bounds,
        transform=transform,
    )


class P202PurityAstTest(unittest.TestCase):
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


class TerrainMapTest(unittest.TestCase):
    """地形通行代价、越界拦截、底图掩膜构造与视线检测测试。"""

    def test_terrain_cost_ordering_impassable_and_out_of_bounds(self) -> None:
        region = _make_test_region('r1')
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0)
        self.assertEqual((tmap.grid_width, tmap.grid_height), (10, 10))

        tmap.set_cell_terrain(0, 0, TerrainType.ROAD)
        tmap.set_cell_terrain(1, 0, TerrainType.FLAT_GRASS)
        tmap.set_cell_terrain(2, 0, TerrainType.ROUGH_SLOPE)
        tmap.set_cell_terrain(3, 0, TerrainType.SHALLOW_WATER)
        tmap.set_cell_terrain(4, 0, TerrainType.DEEP_WATER)
        tmap.set_cell_terrain(5, 0, TerrainType.CLIFF_IMPASSABLE)
        tmap.set_cell_terrain(6, 0, TerrainType.UNKNOWN)

        c_road = tmap.get_traversal_cost(WorldCoord('r1', 5.0, 5.0))
        c_grass = tmap.get_traversal_cost(WorldCoord('r1', 15.0, 5.0))
        c_slope = tmap.get_traversal_cost(WorldCoord('r1', 25.0, 5.0))
        c_shallow = tmap.get_traversal_cost(WorldCoord('r1', 35.0, 5.0))
        c_unknown = tmap.get_traversal_cost(WorldCoord('r1', 65.0, 5.0))

        self.assertLess(c_road, c_grass)
        self.assertLess(c_grass, c_slope)
        self.assertLess(c_slope, c_shallow)
        self.assertAlmostEqual(c_unknown, 1.3, places=5)

        deep_pt = WorldCoord('r1', 45.0, 5.0)
        cliff_pt = WorldCoord('r1', 55.0, 5.0)
        self.assertFalse(tmap.is_passable(deep_pt))
        self.assertFalse(tmap.is_passable(cliff_pt))
        self.assertTrue(math.isinf(tmap.get_traversal_cost(deep_pt)))
        self.assertTrue(math.isinf(tmap.get_traversal_cost(cliff_pt)))

        # 越界与跨区域坐标一律视为不可通行
        self.assertFalse(tmap.is_grid_passable(-1, 0))
        self.assertFalse(tmap.is_grid_passable(10, 0))
        self.assertFalse(tmap.is_passable(WorldCoord('r1', -5.0, 5.0)))
        self.assertFalse(tmap.is_passable(WorldCoord('r1', 105.0, 5.0)))
        self.assertFalse(tmap.is_passable(WorldCoord('other_region', 5.0, 5.0)))

    def test_line_of_sight_with_static_wall_add_and_remove(self) -> None:
        region = _make_test_region('r1')
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0)
        start = WorldCoord('r1', 15.0, 55.0)
        end = WorldCoord('r1', 85.0, 55.0)

        self.assertTrue(tmap.is_line_of_sight_clear(start, end))

        # 在连线中段放置悬崖墙
        tmap.set_rect_terrain(5, 4, 5, 6, TerrainType.CLIFF_IMPASSABLE)
        self.assertFalse(tmap.is_line_of_sight_clear(start, end))

        # 移除障碍恢复为道路后，视线重新畅通
        tmap.set_rect_terrain(5, 4, 5, 6, TerrainType.ROAD)
        self.assertTrue(tmap.is_line_of_sight_clear(start, end))

    def test_impassable_mask_and_color_rule_constructors(self) -> None:
        region = _make_test_region('r1')
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask[20:40, 20:40] = 255
        tmap_mask = TerrainMap.from_impassable_mask(region, mask, cell_size_world=10.0)
        self.assertFalse(tmap_mask.is_passable(WorldCoord('r1', 25.0, 25.0)))
        self.assertTrue(tmap_mask.is_passable(WorldCoord('r1', 75.0, 75.0)))

        # 构造合成 BGR 底图：绿色草地 + 左上深蓝色深水 + 右下纯黑悬崖
        img = np.full((100, 100, 3), (60, 180, 70), dtype=np.uint8)  # 绿色草地
        img[0:30, 0:30] = (140, 60, 15)                              # 深蓝色水体 (HSV H~110)
        img[70:100, 70:100] = (5, 5, 5)                              # 纯黑悬崖/虚空
        tmap_color = TerrainMap.from_base_map_color_rules(region, img, cell_size_world=10.0)
        self.assertEqual(tmap_color.get_cell_terrain(1, 1), TerrainType.DEEP_WATER)
        self.assertEqual(tmap_color.get_cell_terrain(8, 8), TerrainType.CLIFF_IMPASSABLE)
        self.assertEqual(tmap_color.get_cell_terrain(5, 5), TerrainType.FLAT_GRASS)
        self.assertFalse(tmap_color.is_passable(WorldCoord('r1', 15.0, 15.0)))
        self.assertFalse(tmap_color.is_passable(WorldCoord('r1', 85.0, 85.0)))
        self.assertTrue(tmap_color.is_passable(WorldCoord('r1', 55.0, 55.0)))

    def test_dynamic_obstacles_lifecycle_and_json_roundtrip(self) -> None:
        region = _make_test_region('r1')
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)

        soft_pt = WorldCoord('r1', 25.0, 25.0)
        hard_pt = WorldCoord('r1', 55.0, 55.0)
        self.assertAlmostEqual(tmap.get_traversal_cost(soft_pt), 1.0, places=5)

        soft_obs = DynamicObstacle(
            obstacle_id='obs_soft',
            region_id='r1',
            center=soft_pt,
            radius_world=8.0,
            penalty_cost=4.5,
            is_hard_block=False,
            reason='crowd_slowdown',
            created_at=100.0,
            expires_at=130.0,
        )
        hard_obs = DynamicObstacle(
            obstacle_id='obs_hard',
            region_id='r1',
            center=hard_pt,
            radius_world=6.0,
            penalty_cost=0.0,
            is_hard_block=True,
            reason='stuck_wall',
            created_at=100.0,
            expires_at=160.0,
        )
        tmap.add_dynamic_obstacle(soft_obs)
        tmap.add_dynamic_obstacle(hard_obs)

        # 软惩罚叠加但不阻断通行
        self.assertTrue(tmap.is_passable(soft_pt, now_monotonic=110.0))
        self.assertAlmostEqual(tmap.get_traversal_cost(soft_pt, now_monotonic=110.0), 5.5, places=5)

        # 硬阻断直接不可通行，且阻断穿过该区域的视线
        self.assertFalse(tmap.is_passable(hard_pt, now_monotonic=110.0))
        self.assertTrue(math.isinf(tmap.get_traversal_cost(hard_pt, now_monotonic=110.0)))
        self.assertFalse(
            tmap.is_line_of_sight_clear(
                WorldCoord('r1', 35.0, 55.0),
                WorldCoord('r1', 75.0, 55.0),
                now_monotonic=110.0,
            )
        )

        # 严格 JSON 序列化与反序列化往返一致性
        serialized = json.dumps(tmap.to_dict(), ensure_ascii=False)
        restored = TerrainMap.from_dict(json.loads(serialized))
        self.assertAlmostEqual(restored.get_traversal_cost(soft_pt, now_monotonic=110.0), 5.5, places=5)
        self.assertFalse(restored.is_passable(hard_pt, now_monotonic=110.0))

        # 过期清理：t=135 清理软障碍；t=165 清理硬障碍
        removed_1 = restored.prune_expired(135.0)
        self.assertEqual(removed_1, 1)
        self.assertAlmostEqual(restored.get_traversal_cost(soft_pt, now_monotonic=135.0), 1.0, places=5)
        self.assertFalse(restored.is_passable(hard_pt, now_monotonic=135.0))

        removed_2 = restored.prune_expired(165.0)
        self.assertEqual(removed_2, 1)
        self.assertTrue(restored.is_passable(hard_pt, now_monotonic=165.0))
        self.assertTrue(
            restored.is_line_of_sight_clear(
                WorldCoord('r1', 35.0, 55.0),
                WorldCoord('r1', 75.0, 55.0),
                now_monotonic=165.0,
            )
        )


class WaypointGraphTest(unittest.TestCase):
    """传送点查询、拓扑边管理、JSON 持久化与真实 routes/_stations.json 适配测试。"""

    def test_nearest_teleport_filtering_edges_and_json_persistence(self) -> None:
        graph = WaypointGraph()
        tp_locked_close = WaypointNode(
            waypoint_id='r1:tp_locked',
            name='未解锁近点',
            region_id='r1',
            coord=WorldCoord('r1', 12.0, 10.0),
            kind='teleport_pillar',
            unlocked=False,
        )
        tp_open_mid = WaypointNode(
            waypoint_id='r1:tp_mid',
            name='已解锁中点',
            region_id='r1',
            coord=WorldCoord('r1', 25.0, 10.0),
            kind='teleport_pillar',
            unlocked=True,
        )
        tp_open_far = WaypointNode(
            waypoint_id='r1:tp_far',
            name='已解锁远点',
            region_id='r1',
            coord=WorldCoord('r1', 80.0, 10.0),
            kind='teleport_pillar',
            unlocked=True,
        )
        junction_close = WaypointNode(
            waypoint_id='r1:junc',
            name='路口',
            region_id='r1',
            coord=WorldCoord('r1', 11.0, 10.0),
            kind='junction',
            unlocked=True,
        )
        other_region_tp = WaypointNode(
            waypoint_id='r2:tp',
            name='其他区域传送点',
            region_id='r2',
            coord=WorldCoord('r2', 10.0, 10.0),
            kind='teleport_pillar',
            unlocked=True,
        )
        for n in (tp_locked_close, tp_open_mid, tp_open_far, junction_close, other_region_tp):
            graph.add_node(n)

        graph.add_edge(WaypointEdge('r1:tp_mid', 'r1:junc', distance_world=14.0, traversal_cost=15.0, bidirectional=True))

        query = WorldCoord('r1', 10.0, 10.0)
        nearest = graph.find_nearest_teleport(query)
        self.assertIsNotNone(nearest)
        assert nearest is not None
        node, dist = nearest
        self.assertEqual(node.waypoint_id, 'r1:tp_mid')
        self.assertAlmostEqual(dist, 15.0, places=5)

        # max_distance 阈值过滤
        self.assertIsNone(graph.find_nearest_teleport(query, max_distance=10.0))

        # 双向邻居与解锁过滤
        neighbors = graph.get_neighbors('r1:junc')
        self.assertEqual([n.waypoint_id for n, _ in neighbors], ['r1:tp_mid'])
        self.assertEqual(len(graph.list_nodes(region_id='r1', only_unlocked=True)), 3)
        self.assertEqual(len(graph.list_nodes(region_id='r1', only_unlocked=False)), 4)

        # JSON 文件持久化往返
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / 'waypoints.json'
            graph.save_to_json(out_file)
            loaded = WaypointGraph.load_from_json(out_file)
            self.assertEqual(len(loaded), len(graph))
            self.assertEqual(len(loaded.list_edges()), 1)
            re_nearest = loaded.find_nearest_teleport(query)
            self.assertIsNotNone(re_nearest)
            assert re_nearest is not None
            self.assertEqual(re_nearest[0].waypoint_id, 'r1:tp_mid')

    def test_from_legacy_stations_adapts_real_routes_stations(self) -> None:
        manifest_path = REPO_ROOT / 'routes' / '_manifest.json'
        stations_path = REPO_ROOT / 'routes' / '_stations.json'
        region = RegionRegistry.from_legacy_manifest(manifest_path, region_id='wishfield')
        graph = WaypointGraph.from_legacy_stations(stations_path, region=region)

        nodes = graph.list_nodes(region_id='wishfield', kind='teleport_pillar', only_unlocked=True)
        self.assertEqual(len(nodes), 5)
        self.assertEqual(len(graph.list_edges()), 0)  # 严禁绑定固定采集顺序

        names = {n.name for n in nodes}
        self.assertEqual(names, {'晶簇之谷', '繁星之滨', '无界枢纽', '主岛', '海滩'})
        for n in nodes:
            self.assertTrue(region.bounds.contains(n.coord), f'站台坐标越界: {n.name} {n.coord}')

        # 验证靠近「主岛」(145, 5) 时能准确返回「主岛」流转之柱
        nearest = graph.find_nearest_teleport(WorldCoord('wishfield', 140.0, 8.0))
        self.assertIsNotNone(nearest)
        assert nearest is not None
        self.assertEqual(nearest[0].name, '主岛')
        self.assertAlmostEqual(nearest[1], math.hypot(5.0, -3.0), places=5)


if __name__ == '__main__':
    unittest.main()
