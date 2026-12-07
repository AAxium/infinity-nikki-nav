"""P2 阶段端到端整合验收测试：地图子系统 + SQLite 资源数据库 + 历史路线去序迁移。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from core.contracts import ResourceStatus, WorldCoord
from core.mapping import (
    DynamicObstacle,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WaypointGraph,
)
from core.resource import ResourceManager
from core.storage import NavDatabase
from tools.migrate_legacy_routes import FORBIDDEN_ORDER_KEYS, seed_database_and_json

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class P2EndToEndPurityAstTest(unittest.TestCase):
    """AST 零依赖门禁：core/ 全包与 tools/migrate_legacy_routes.py 零禁用依赖。"""

    def test_core_and_migration_tool_zero_forbidden_imports(self) -> None:
        targets = sorted((REPO_ROOT / 'core').rglob('*.py'))
        targets.append(REPO_ROOT / 'tools' / 'migrate_legacy_routes.py')
        violations = []
        for py_file in targets:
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
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')


def _create_temp_legacy_routes_fixture(base_tmp: Path) -> Path:
    """在临时目录构造迁移器单元测试用夹具（复用 maps/wishfield/ 真实底图与传送柱）。"""
    fixture_dir = base_tmp / 'legacy_routes_fixture'
    fixture_dir.mkdir(parents=True, exist_ok=True)
    wishfield = REPO_ROOT / 'maps' / 'wishfield'
    for fname in ('_manifest.json', '_stations.json', '_map-frame.png'):
        shutil.copy2(wishfield / fname, fixture_dir / fname)
    # 写入 8 份模拟旧路线文件（含 1 处重复点用于验证空间去重）
    points = [
        (145.0, 20.0, '星光微尘'), (155.0, 28.0, '星光微尘'), (145.5, 20.5, '星光微尘'),
        (165.0, 35.0, '星之魄'), (180.0, 45.0, '星光微尘'), (195.0, 55.0, '星之魄'),
        (-120.0, 40.0, '星光微尘'), (-250.0, 20.0, '星之魄'),
    ]
    for idx, (x, y, label) in enumerate(points, start=1):
        payload = {
            'region': '测试区',
            'status': 'calibrated',
            'waypoints': [[x, y]],
            'legs': [{'action': 'collect', 'at': [x, y], 'label': label, 'hint': ''}],
        }
        (fixture_dir / f'P{idx}.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    return fixture_dir


class P2MappingAndResourceIntegrationTest(unittest.TestCase):
    """P2 全链路联调：历史路线去序迁移 + 持久化恢复 + 地图/动态障碍/资源联动。"""

    def test_real_legacy_routes_migration_and_restart_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fixture_dir = _create_temp_legacy_routes_fixture(Path(tmpdir))
            out_dir = Path(tmpdir) / 'seed'
            db_path = Path(tmpdir) / 'nav.db'

            summary = seed_database_and_json(
                routes_dir=fixture_dir,
                output_dir=out_dir,
                db_path=db_path,
                region_id='wishfield',
                merge_radius=3.0,
            )
            stats = summary['stats']
            self.assertEqual(stats['regions_count'], 1)
            self.assertEqual(stats['waypoints_count'], 5)
            self.assertEqual(stats['route_files_scanned'], 8)
            self.assertGreater(stats['raw_collect_points'], 0)
            self.assertGreater(stats['deduplicated_resources'], 0)
            self.assertGreaterEqual(stats['merged_duplicates'], 1)

            # 校验导出的 JSON 与所有节点元数据严禁包含固定路线序号字段
            seed_json = json.loads((out_dir / 'resources_seed.json').read_text(encoding='utf-8'))
            self.assertEqual(len(seed_json['nodes']), stats['deduplicated_resources'])
            for item in seed_json['nodes']:
                self.assertEqual(set(item.keys()) & FORBIDDEN_ORDER_KEYS, set())
                meta = item.get('metadata') or {}
                self.assertEqual(set(meta.keys()) & FORBIDDEN_ORDER_KEYS, set())

            # 重新加载区域 JSON、传送点 JSON 与关闭重启后的 SQLite DB
            reg_loaded = RegionRegistry.load_from_json(out_dir / 'regions.json')
            wp_loaded = WaypointGraph.load_from_json(out_dir / 'waypoints.json')
            region = reg_loaded.get_region('wishfield')
            self.assertIsNotNone(region)
            assert region is not None
            self.assertEqual(len(wp_loaded.list_nodes(region_id='wishfield')), 5)
            self.assertEqual(len(wp_loaded.list_edges()), 0)

            with NavDatabase(db_path) as db_reopened:
                self.assertEqual(db_reopened.journal_mode, 'wal')
                mgr = ResourceManager(db_reopened)
                nodes = mgr.query_available_nodes(region_id='wishfield', now_ts=1e12)
                self.assertEqual(len(nodes), stats['deduplicated_resources'])
                for n in nodes:
                    self.assertTrue(region.bounds.contains(n.coord))

    def test_map_terrain_waypoint_and_resource_dynamic_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fixture_dir = _create_temp_legacy_routes_fixture(Path(tmpdir))
            out_dir = Path(tmpdir) / 'seed'
            db_path = Path(tmpdir) / 'nav.db'

            seed_database_and_json(
                routes_dir=fixture_dir,
                output_dir=out_dir,
                db_path=db_path,
                region_id='wishfield',
                merge_radius=3.0,
            )
            reg = RegionRegistry.load_from_json(out_dir / 'regions.json')
            region = reg.get_region('wishfield')
            assert region is not None
            wp_graph = WaypointGraph.load_from_json(out_dir / 'waypoints.json')
            tmap = TerrainMap.create_passable_default(
                region=region,
                cell_size_world=10.0,
                default_terrain=TerrainType.FLAT_GRASS,
            )

            with NavDatabase(db_path) as db:
                mgr = ResourceManager(db)
                player_pos = WorldCoord('wishfield', 140.0, 10.0)

                # 1. 查询当前区域内可用资源点（按距离排序）
                candidates = mgr.query_available_nodes(
                    region_id='wishfield',
                    center=player_pos,
                    max_radius=250.0,
                    now_ts=1000.0,
                )
                self.assertGreaterEqual(len(candidates), 2)
                first_target = candidates[0]
                second_target = candidates[1]

                # 2. 模拟行进至 first_target 途中遭遇障碍阻挡 -> 写入 TerrainMap 与 DB
                mid_x = 0.5 * (player_pos.x + first_target.coord.x)
                mid_y = 0.5 * (player_pos.y + first_target.coord.y)
                blocker = DynamicObstacle(
                    obstacle_id='obs_mid_block',
                    region_id='wishfield',
                    center=WorldCoord('wishfield', mid_x, mid_y),
                    radius_world=12.0,
                    penalty_cost=0.0,
                    is_hard_block=True,
                    reason='runtime_stuck_wall',
                    created_at=1005.0,
                    expires_at=1605.0,
                )
                tmap.add_dynamic_obstacle(blocker)
                db.upsert_obstacle_hotspot(blocker)

                self.assertFalse(tmap.is_passable(blocker.center, now_monotonic=1010.0))
                self.assertFalse(
                    tmap.is_line_of_sight_clear(player_pos, first_target.coord, now_monotonic=1010.0)
                )

                # 3. 目标失效屏蔽并记录重规划事件
                mgr.mark_unavailable(
                    first_target.node_id,
                    reason='blocked_or_already_collected',
                    now_ts=1010.0,
                    retry_after_sec=300.0,
                )
                db.add_replan_event(
                    region_id='wishfield',
                    trigger_reason='target_unavailable_and_blocked',
                    old_target_id=first_target.node_id,
                    new_target_id=second_target.node_id,
                    timestamp=1010.0,
                    details={'obstacle_id': blocker.obstacle_id},
                )

                # 4. 再次查询可用资源点：first_target 已被剔除，second_target 顺位成为新首选
                updated_candidates = mgr.query_available_nodes(
                    region_id='wishfield',
                    center=player_pos,
                    max_radius=250.0,
                    now_ts=1015.0,
                )
                updated_ids = [n.node_id for n in updated_candidates]
                self.assertNotIn(first_target.node_id, updated_ids)
                self.assertEqual(updated_ids[0], second_target.node_id)

                # 5. 最近已解锁传送点查询正常返回
                nearest_tp = wp_graph.find_nearest_teleport(player_pos)
                self.assertIsNotNone(nearest_tp)
                assert nearest_tp is not None
                self.assertEqual(nearest_tp[0].name, '主岛')

                # 6. 验证 DB 中障碍热区与重规划事件均持久化可读
                self.assertEqual(len(db.list_obstacle_hotspots(region_id='wishfield', now_ts=1015.0)), 1)
                self.assertEqual(len(db.list_replan_events(region_id='wishfield')), 1)
                self.assertEqual(mgr.get_node(first_target.node_id).status, ResourceStatus.UNAVAILABLE)


if __name__ == '__main__':
    unittest.main()
