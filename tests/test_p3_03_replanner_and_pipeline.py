"""P3-03 单元测试：7 类事件驱动动态重规划引擎、统一门面 DynamicPlanner 与 SQLite 审计落库。"""
from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest

from core.contracts import ResourceNode, ResourceStatus, WorldCoord
from core.mapping import (
    CoordinateTransform,
    DynamicObstacle,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WorldBounds,
)
from core.planner import (
    CollectionGoal,
    DynamicPlanner,
    ReplanConfig,
    ReplanTrigger,
)
from core.resource import ResourceManager
from core.storage import NavDatabase

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_region(region_id: str, size: float = 200.0) -> RegionDescriptor:
    return RegionDescriptor(
        region_id=region_id,
        name=f'测试区域_{region_id}',
        base_map_path='',
        image_size=(int(size), int(size)),
        bounds=WorldBounds(0.0, 0.0, size, size),
        transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
    )


class P303PurityAstTest(unittest.TestCase):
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


class DynamicReplannerAndPipelineTest(unittest.TestCase):
    """覆盖全部 7 类重规划事件、L1-L2 不可达顺位降级与 SQLite 审计落库。"""

    def _build_env(self, db: NavDatabase):
        r1 = _make_region('r1', 200.0)
        r2 = _make_region('r2', 200.0)
        registry = RegionRegistry()
        registry.register_region(r1, set_active=True)
        registry.register_region(r2)
        tmap_r1 = TerrainMap.create_passable_default(r1, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
        tmap_r2 = TerrainMap.create_passable_default(r2, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
        mgr = ResourceManager(db)
        planner = DynamicPlanner(
            region_registry=registry,
            terrain_maps={'r1': tmap_r1, 'r2': tmap_r2},
            resource_manager=mgr,
            db=db,
            replan_config=ReplanConfig(
                off_route_threshold_world=15.0,
                off_route_cooldown_sec=2.0,
                discovery_distance_advantage_ratio=0.75,
            ),
        )
        return planner, mgr, tmap_r1, tmap_r2

    def test_all_seven_replan_triggers(self) -> None:
        with NavDatabase(':memory:') as db:
            planner, mgr, tmap_r1, _ = self._build_env(db)
            mgr.upsert_node(ResourceNode('n1', 'stardust', WorldCoord('r1', 85.0, 55.0), est_qty=1, confidence=0.95), now_ts=100.0)
            mgr.upsert_node(ResourceNode('n2', 'stardust', WorldCoord('r1', 145.0, 55.0), est_qty=1, confidence=0.95), now_ts=100.0)
            mgr.upsert_node(ResourceNode('n_star', 'starlight', WorldCoord('r1', 65.0, 115.0), est_qty=2, confidence=0.95), now_ts=100.0)
            mgr.upsert_node(ResourceNode('n_r2', 'stardust', WorldCoord('r2', 55.0, 55.0), est_qty=2, confidence=0.95), now_ts=100.0)

            goal = CollectionGoal(target_counts={'stardust': 5})
            player = WorldCoord('r1', 15.0, 55.0)

            # 初始规划选中 n1（最近）
            p0 = planner.plan_next(player, goal, now_ts=100.0)
            self.assertTrue(p0.has_plan)
            assert p0.selected_target is not None and p0.planned_path is not None
            self.assertEqual(p0.selected_target.node_id, 'n1')

            # 事件 1：NEW_RESOURCE_DISCOVERED（更远点 -> 不打断当前计划）
            far_new = mgr.report_discovered_node('stardust', WorldCoord('r1', 175.0, 55.0), confidence=0.95, now_ts=101.0)
            p_far = planner.plan_next(
                player, goal,
                current_target=p0.selected_target,
                current_path=p0.planned_path,
                trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                discovered_node=far_new,
                now_ts=101.0,
            )
            self.assertFalse(p_far.replan_decision.should_replan)
            self.assertEqual(p_far.selected_target.node_id, 'n1')

            # 事件 1b：NEW_RESOURCE_DISCOVERED（更近高优新点 -> FULL_RESELECT 立即切换）
            near_new = mgr.report_discovered_node('stardust', WorldCoord('r1', 35.0, 55.0), confidence=0.98, now_ts=102.0)
            p_near = planner.plan_next(
                player, goal,
                current_target=p0.selected_target,
                current_path=p0.planned_path,
                trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                discovered_node=near_new,
                now_ts=102.0,
            )
            self.assertTrue(p_near.replan_decision.should_replan)
            self.assertEqual(p_near.replan_decision.replan_scope, 'FULL_RESELECT')
            assert p_near.selected_target is not None
            self.assertEqual(p_near.selected_target.node_id, near_new.node_id)

            # 事件 2：TARGET_COLLECTED（采集 near_new 后切换至 n1）
            mgr.mark_collected(near_new.node_id, actual_yield=1, now_ts=105.0)
            p_col = planner.plan_next(
                WorldCoord('r1', 35.0, 55.0), goal,
                current_target=p_near.selected_target,
                current_path=p_near.planned_path,
                trigger=ReplanTrigger.TARGET_COLLECTED,
                now_ts=105.0,
            )
            self.assertTrue(p_col.has_plan)
            self.assertEqual(p_col.replan_decision.trigger, ReplanTrigger.TARGET_COLLECTED)
            assert p_col.selected_target is not None and p_col.planned_path is not None
            self.assertEqual(p_col.selected_target.node_id, 'n1')

            # 事件 3：OFF_ROUTE（偏离航线 25 > 15 -> PATH_ONLY，不换目标仅重算起点路径）
            deviated_pos = WorldCoord('r1', 55.0, 80.0)
            p_off = planner.plan_next(
                deviated_pos, goal,
                current_target=p_col.selected_target,
                current_path=p_col.planned_path,
                trigger=ReplanTrigger.OFF_ROUTE,
                last_replan_ts=105.0,
                now_ts=110.0,
            )
            self.assertTrue(p_off.replan_decision.should_replan)
            self.assertEqual(p_off.replan_decision.replan_scope, 'PATH_ONLY')
            assert p_off.selected_target is not None and p_off.planned_path is not None
            self.assertEqual(p_off.selected_target.node_id, 'n1')
            self.assertAlmostEqual(p_off.planned_path.waypoints[0].y, 80.0)

            # 事件 4：PATH_BLOCKED（前方插入硬障碍 -> 更新地形与 DB 并重规划绕障）
            obs = DynamicObstacle(
                obstacle_id='obs_front',
                region_id='r1',
                center=WorldCoord('r1', 65.0, 65.0),
                radius_world=12.0,
                is_hard_block=True,
                reason='rock_stuck',
                created_at=115.0,
                expires_at=600.0,
            )
            p_blk = planner.plan_next(
                deviated_pos, goal,
                current_target=p_off.selected_target,
                current_path=p_off.planned_path,
                trigger=ReplanTrigger.PATH_BLOCKED,
                new_obstacle=obs,
                now_ts=115.0,
            )
            self.assertTrue(p_blk.has_plan)
            self.assertEqual(p_blk.replan_decision.trigger, ReplanTrigger.PATH_BLOCKED)
            self.assertFalse(tmap_r1.is_passable(obs.center, now_monotonic=116.0))
            self.assertEqual(len(db.list_obstacle_hotspots(region_id='r1')), 1)

            # 事件 5：TARGET_UNAVAILABLE（当前目标失效 -> 自动 mark_unavailable 并切换至次优）
            assert p_blk.selected_target is not None
            unavail_id = p_blk.selected_target.node_id
            p_unav = planner.plan_next(
                deviated_pos, goal,
                current_target=p_blk.selected_target,
                current_path=p_blk.planned_path,
                trigger=ReplanTrigger.TARGET_UNAVAILABLE,
                unavailable_reason='already_harvested',
                now_ts=120.0,
            )
            self.assertTrue(p_unav.has_plan)
            self.assertEqual(mgr.get_node(unavail_id).status, ResourceStatus.UNAVAILABLE)
            assert p_unav.selected_target is not None
            self.assertNotEqual(p_unav.selected_target.node_id, unavail_id)

            # 事件 6：GOAL_CHANGED（用户改为只采 starlight -> 切换至 n_star）
            new_goal = CollectionGoal(target_counts={'starlight': 2})
            p_goal = planner.plan_next(
                deviated_pos, new_goal,
                current_target=p_unav.selected_target,
                current_path=p_unav.planned_path,
                trigger=ReplanTrigger.GOAL_CHANGED,
                now_ts=125.0,
            )
            self.assertTrue(p_goal.has_plan)
            self.assertEqual(p_goal.replan_decision.trigger, ReplanTrigger.GOAL_CHANGED)
            assert p_goal.selected_target is not None
            self.assertEqual(p_goal.selected_target.node_id, 'n_star')

            # 事件 7：REGION_CHANGED（玩家传送至 r2 -> 切换至 r2 的 n_r2）
            r2_goal = CollectionGoal(target_counts={'stardust': 3}, allowed_regions={'r2'})
            p_reg = planner.plan_next(
                WorldCoord('r2', 15.0, 15.0), r2_goal,
                current_target=p_goal.selected_target,
                current_path=p_goal.planned_path,
                trigger=ReplanTrigger.REGION_CHANGED,
                now_ts=130.0,
            )
            self.assertTrue(p_reg.has_plan)
            self.assertEqual(p_reg.replan_decision.trigger, ReplanTrigger.REGION_CHANGED)
            assert p_reg.selected_target is not None
            self.assertEqual(p_reg.selected_target.node_id, 'n_r2')

    def test_l1_l2_unreachable_fallback_selects_second_best(self) -> None:
        with NavDatabase(':memory:') as db:
            planner, mgr, tmap_r1, _ = self._build_env(db)
            # n_trapped 距起点仅 30 但被悬崖四面围死；n_reachable 距起点 90 但道路畅通
            mgr.upsert_node(ResourceNode('n_trapped', 'stardust', WorldCoord('r1', 45.0, 55.0), est_qty=3, confidence=0.99), now_ts=100.0)
            mgr.upsert_node(ResourceNode('n_reachable', 'stardust', WorldCoord('r1', 105.0, 55.0), est_qty=1, confidence=0.90), now_ts=100.0)

            tmap_r1.set_rect_terrain(3, 4, 5, 6, TerrainType.CLIFF_IMPASSABLE)
            tmap_r1.set_cell_terrain(4, 5, TerrainType.ROAD)  # 中心格可站但无法进入

            res = planner.plan_next(
                WorldCoord('r1', 15.0, 55.0),
                CollectionGoal(target_counts={'stardust': 5}),
                now_ts=100.0,
            )
            self.assertTrue(res.has_plan)
            assert res.selected_target is not None and res.planned_path is not None
            self.assertEqual(res.selected_target.node_id, 'n_reachable')
            self.assertEqual(res.skipped_unreachable_ids, ['n_trapped'])
            self.assertEqual(res.evaluated_candidates_count, 2)
            self.assertGreaterEqual(len(res.planned_path.waypoints), 2)

    def test_replan_events_audit_persisted_in_sqlite_tempdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / 'audit_nav.db'
            with NavDatabase(db_path) as db:
                planner, mgr, _, _ = self._build_env(db)
                mgr.upsert_node(ResourceNode('n_a', 'stardust', WorldCoord('r1', 45.0, 55.0), est_qty=1, confidence=0.95), now_ts=100.0)
                mgr.upsert_node(ResourceNode('n_b', 'stardust', WorldCoord('r1', 95.0, 55.0), est_qty=1, confidence=0.95), now_ts=100.0)
                goal = CollectionGoal(target_counts={'stardust': 5})
                p0 = planner.plan_next(WorldCoord('r1', 15.0, 55.0), goal, now_ts=100.0)
                assert p0.selected_target is not None and p0.planned_path is not None
                self.assertEqual(p0.selected_target.node_id, 'n_a')

                # 触发 TARGET_UNAVAILABLE 重规划并写入审计日志
                p1 = planner.plan_next(
                    WorldCoord('r1', 35.0, 55.0),
                    goal,
                    current_target=p0.selected_target,
                    current_path=p0.planned_path,
                    trigger=ReplanTrigger.TARGET_UNAVAILABLE,
                    unavailable_reason='empty_spot',
                    now_ts=105.0,
                )
                self.assertTrue(p1.has_plan)
                assert p1.selected_target is not None
                self.assertEqual(p1.selected_target.node_id, 'n_b')

            # 关闭并重新打开数据库，验证 replan_events 完整持久化
            with NavDatabase(db_path) as db2:
                events = db2.list_replan_events(region_id='r1')
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]['trigger_reason'], 'TARGET_UNAVAILABLE')
                self.assertEqual(events[0]['old_target_id'], 'n_a')
                self.assertEqual(events[0]['new_target_id'], 'n_b')


if __name__ == '__main__':
    unittest.main()
