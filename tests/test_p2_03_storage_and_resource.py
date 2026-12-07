"""P2-03 单元测试：SQLite WAL 持久化引擎与动态资源全生命周期管理器。"""
from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest

from core.contracts import ResourceNode, ResourceStatus, WorldCoord
from core.mapping.terrain import DynamicObstacle
from core.resource import ResourceManager
from core.storage import NavDatabase, SCHEMA_VERSION

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class P203PurityAstTest(unittest.TestCase):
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


class NavDatabasePersistenceTest(unittest.TestCase):
    """SQLite WAL 模式与跨连接重启持久化验证（严格使用临时目录）。"""

    def test_wal_mode_and_cross_restart_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / 'sub' / 'nav.db'

            # 首次打开写入 4 张核心表
            with NavDatabase(db_path) as db:
                self.assertEqual(db.journal_mode, 'wal')
                self.assertEqual(db.schema_version, SCHEMA_VERSION)

                mgr = ResourceManager(db)
                node = ResourceNode(
                    node_id='wf:stardust:001',
                    material_type='stardust',
                    coord=WorldCoord('wishfield', 120.5, -45.25),
                    est_qty=3,
                    status=ResourceStatus.AVAILABLE,
                    confidence=0.92,
                    z=12.5,
                    respawn_seconds=3600.0,
                    metadata={'cluster': 'main_island'},
                )
                mgr.upsert_node(node, now_ts=1000.0)
                db.add_collection_log('wf:stardust:001', 'stardust', actual_yield=3, success=True, timestamp=1010.0, notes='ok')

                obs = DynamicObstacle(
                    obstacle_id='obs_001',
                    region_id='wishfield',
                    center=WorldCoord('wishfield', 50.0, 60.0),
                    radius_world=6.0,
                    penalty_cost=4.0,
                    is_hard_block=True,
                    reason='stuck_rock',
                    created_at=1000.0,
                    expires_at=2000.0,
                )
                db.upsert_obstacle_hotspot(obs)
                db.add_replan_event(
                    region_id='wishfield',
                    trigger_reason='obstacle_blocked',
                    old_target_id='wf:stardust:001',
                    new_target_id='wf:stardust:002',
                    timestamp=1020.0,
                    details={'retry': 1},
                )

            # 关闭并重新打开，验证数据 100% 保留
            with NavDatabase(db_path) as db2:
                self.assertEqual(db2.journal_mode, 'wal')
                mgr2 = ResourceManager(db2)
                loaded = mgr2.get_node('wf:stardust:001')
                self.assertIsNotNone(loaded)
                assert loaded is not None
                self.assertAlmostEqual(loaded.coord.x, 120.5)
                self.assertAlmostEqual(loaded.coord.y, -45.25)
                self.assertAlmostEqual(loaded.z, 12.5)
                self.assertEqual(loaded.expected_yield, 3)
                self.assertEqual(loaded.metadata.get('cluster'), 'main_island')

                logs = db2.list_collection_logs('wf:stardust:001')
                self.assertEqual(len(logs), 1)
                self.assertEqual(logs[0]['actual_yield'], 3)

                hotspots = db2.list_obstacle_hotspots(region_id='wishfield', now_ts=1500.0)
                self.assertEqual(len(hotspots), 1)
                self.assertTrue(hotspots[0].is_hard_block)
                self.assertEqual(db2.prune_expired_obstacles(2500.0), 1)
                self.assertEqual(len(db2.list_obstacle_hotspots(region_id='wishfield')), 0)

                events = db2.list_replan_events(region_id='wishfield')
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]['trigger_reason'], 'obstacle_blocked')
                self.assertEqual(events[0]['details']['retry'], 1)


class ResourceManagerLifecycleTest(unittest.TestCase):
    """空间检索、冷却自动恢复、点位失效屏蔽、动态发现去重与 JSON 往返测试。"""

    def test_spatial_query_and_cooldown_auto_recovery(self) -> None:
        with NavDatabase(':memory:') as db:
            mgr = ResourceManager(db)
            nodes = [
                ResourceNode('n_near', 'stardust', WorldCoord('r1', 10.0, 0.0), est_qty=2, confidence=0.95, respawn_seconds=600.0),
                ResourceNode('n_far', 'stardust', WorldCoord('r1', 80.0, 0.0), est_qty=3, confidence=0.90, respawn_seconds=600.0),
                ResourceNode('n_lowconf', 'stardust', WorldCoord('r1', 12.0, 0.0), est_qty=1, confidence=0.30, respawn_seconds=600.0),
                ResourceNode('n_other_mat', 'blossoms', WorldCoord('r1', 5.0, 0.0), est_qty=1, confidence=0.99, respawn_seconds=600.0),
                ResourceNode('n_other_reg', 'stardust', WorldCoord('r2', 5.0, 0.0), est_qty=1, confidence=0.99, respawn_seconds=600.0),
            ]
            for n in nodes:
                mgr.upsert_node(n, now_ts=100.0)

            center = WorldCoord('r1', 0.0, 0.0)
            found = mgr.query_available_nodes(
                material_types=['stardust'],
                region_id='r1',
                center=center,
                max_radius=50.0,
                min_confidence=0.5,
                now_ts=100.0,
            )
            self.assertEqual([n.node_id for n in found], ['n_near'])

            # 采集 n_near -> 进入 COLLECTED_COOLDOWN，立即查询不可见
            collected = mgr.mark_collected('n_near', actual_yield=2, now_ts=200.0, respawn_seconds=600.0)
            self.assertEqual(collected.status, ResourceStatus.COLLECTED_COOLDOWN)
            self.assertEqual(collected.next_available_at, 800.0)

            during_cd = mgr.query_available_nodes(
                material_types=['stardust'],
                region_id='r1',
                center=center,
                max_radius=50.0,
                min_confidence=0.5,
                now_ts=500.0,
            )
            self.assertEqual(during_cd, [])

            # 时间推进超过 respawn_seconds -> 自动恢复为 AVAILABLE 并持久化
            after_cd = mgr.query_available_nodes(
                material_types=['stardust'],
                region_id='r1',
                center=center,
                max_radius=50.0,
                min_confidence=0.5,
                now_ts=805.0,
            )
            self.assertEqual([n.node_id for n in after_cd], ['n_near'])
            reloaded = mgr.get_node('n_near')
            self.assertIsNotNone(reloaded)
            assert reloaded is not None
            self.assertEqual(reloaded.status, ResourceStatus.AVAILABLE)
            self.assertIsNone(reloaded.next_available_at)

    def test_mark_unavailable_and_dynamic_discovery_dedup(self) -> None:
        with NavDatabase(':memory:') as db:
            mgr = ResourceManager(db)

            # 首次发现新建点位
            n1 = mgr.report_discovered_node(
                material_type='starlight',
                coord=WorldCoord('r1', 100.0, 200.0),
                confidence=0.70,
                merge_radius=3.0,
                now_ts=1000.0,
            )
            # 在 merge_radius=3.0 内再次观测 -> 合并更新同一 node_id 且提升置信度
            n1_merged = mgr.report_discovered_node(
                material_type='starlight',
                coord=WorldCoord('r1', 101.0, 201.0),
                confidence=0.85,
                merge_radius=3.0,
                now_ts=1005.0,
            )
            self.assertEqual(n1_merged.node_id, n1.node_id)
            self.assertGreater(n1_merged.confidence, 0.85)
            self.assertEqual(n1_merged.metadata.get('observations'), 2)

            # 超出 merge_radius -> 新建独立节点
            n2 = mgr.report_discovered_node(
                material_type='starlight',
                coord=WorldCoord('r1', 110.0, 200.0),
                confidence=0.80,
                merge_radius=3.0,
                now_ts=1010.0,
            )
            self.assertNotEqual(n2.node_id, n1.node_id)

            # 到达 n1 发现点位已被采 -> mark_unavailable 立即屏蔽，仅剩 n2 供重选
            mgr.mark_unavailable(n1.node_id, reason='already_harvested', now_ts=1020.0, retry_after_sec=300.0)
            avail = mgr.query_available_nodes(material_types=['starlight'], region_id='r1', now_ts=1025.0)
            self.assertEqual([n.node_id for n in avail], [n2.node_id])

            # 300s 临时冷却结束后恢复可重查
            avail_later = mgr.query_available_nodes(material_types=['starlight'], region_id='r1', now_ts=1325.0)
            self.assertEqual({n.node_id for n in avail_later}, {n1.node_id, n2.node_id})

    def test_json_export_and_import_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            json_file = Path(tmpdir) / 'resources_seed.json'

            with NavDatabase(':memory:') as db1:
                mgr1 = ResourceManager(db1)
                mgr1.upsert_node(
                    ResourceNode(
                        node_id='wf:n1',
                        material_type='stardust',
                        coord=WorldCoord('wishfield', -167.0, -201.0),
                        est_qty=2,
                        status=ResourceStatus.AVAILABLE,
                        confidence=0.95,
                        z=5.5,
                        respawn_seconds=7200.0,
                        metadata={'tag': 'valley'},
                    ),
                    now_ts=500.0,
                )
                mgr1.upsert_node(
                    ResourceNode(
                        node_id='wf:n2',
                        material_type='starlight',
                        coord=WorldCoord('wishfield', 61.0, -178.0),
                        est_qty=1,
                        status=ResourceStatus.COLLECTED_COOLDOWN,
                        confidence=0.88,
                        last_collected_at=400.0,
                        next_available_at=4000.0,
                        metadata={'tag': 'shore'},
                    ),
                    now_ts=500.0,
                )
                mgr1.export_to_json(json_file, region_id='wishfield')

            with NavDatabase(':memory:') as db2:
                mgr2 = ResourceManager(db2)
                imported = mgr2.import_from_json(json_file, overwrite=False)
                self.assertEqual(imported, 2)

                # overwrite=False 时重复导入不覆盖
                skipped = mgr2.import_from_json(json_file, overwrite=False)
                self.assertEqual(skipped, 0)

                r1 = mgr2.get_node('wf:n1')
                r2 = mgr2.get_node('wf:n2')
                self.assertIsNotNone(r1)
                self.assertIsNotNone(r2)
                assert r1 is not None and r2 is not None
                self.assertAlmostEqual(r1.coord.x, -167.0)
                self.assertAlmostEqual(r1.z, 5.5)
                self.assertEqual(r1.metadata.get('tag'), 'valley')
                self.assertEqual(r2.status, ResourceStatus.COLLECTED_COOLDOWN)
                self.assertAlmostEqual(r2.next_available_at or 0.0, 4000.0)


if __name__ == '__main__':
    unittest.main()
