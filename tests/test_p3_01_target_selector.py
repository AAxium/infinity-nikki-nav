"""P3-01 单元测试：Tier-1 动态目标选择器（多材料配额、传送加速、滞回防抖与失效重选）。"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

from core.contracts import ResourceNode, ResourceStatus, WorldCoord
from core.mapping.waypoints import WaypointGraph, WaypointNode
from core.planner import (
    CollectionGoal,
    SelectionContext,
    TargetSelectionPolicy,
    TargetSelector,
)
from core.resource import ResourceManager
from core.storage import NavDatabase

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class P301PurityAndDecouplingAstTest(unittest.TestCase):
    """AST 门禁：确保 core/ 零禁用依赖，且 Tier-1 与 Tier-2 寻路器严格解耦。"""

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

    def test_target_selector_decoupled_from_grid_pathfinding(self) -> None:
        ts_file = REPO_ROOT / 'core' / 'planner' / 'target_selector.py'
        tree = ast.parse(ts_file.read_text(encoding='utf-8'), filename=str(ts_file))
        forbidden_modules = {'heapq', 'core.mapping.terrain', 'core.planner.pathfinder'}
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in forbidden_modules:
                        found.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in forbidden_modules:
                    found.append(node.module)
        self.assertEqual(found, [], f'Tier-1 target_selector 不应耦合网格寻路模块: {found}')


class TargetSelectorTest(unittest.TestCase):
    """多材料配额、传送加速、滞回防抖、受阻降权与点位失效重选测试。"""

    def test_multi_material_quota_urgency_and_completion_filter(self) -> None:
        with NavDatabase(':memory:') as db:
            mgr = ResourceManager(db)
            mgr.upsert_node(
                ResourceNode('n_x', 'mat_x', WorldCoord('r1', 30.0, 0.0), est_qty=5, confidence=0.95),
                now_ts=100.0,
            )
            mgr.upsert_node(
                ResourceNode('n_y', 'mat_y', WorldCoord('r1', 30.0, 0.0), est_qty=2, confidence=0.95),
                now_ts=100.0,
            )
            selector = TargetSelector(resource_manager=mgr)
            player = WorldCoord('r1', 0.0, 0.0)

            # 初始状态：X 0/30（高产出 5），Y 0/20（产出 2）-> 优先选 X
            goal_start = CollectionGoal(target_counts={'mat_x': 30, 'mat_y': 20}, collected_counts={'mat_x': 0, 'mat_y': 0})
            best_start = selector.select_best_target(SelectionContext(player_coord=player, goal=goal_start, now_ts=100.0))
            self.assertIsNotNone(best_start)
            assert best_start is not None
            self.assertEqual(best_start.node_id, 'n_x')

            # X 接近满额（28/30）：剩余配额仅 2（有效产出被截断为 2 且紧迫度 2/30）-> 自动切换至 Y
            goal_near_full = CollectionGoal(target_counts={'mat_x': 30, 'mat_y': 20}, collected_counts={'mat_x': 28, 'mat_y': 0})
            ranked_near = selector.select_targets(SelectionContext(player_coord=player, goal=goal_near_full, now_ts=100.0))
            self.assertEqual([c.node_id for c in ranked_near], ['n_y', 'n_x'])
            self.assertEqual(ranked_near[1].expected_yield, 2)  # 溢出配额不虚高计分

            # X 满额（30/30）：100% 过滤 X，仅返回 Y
            goal_x_done = CollectionGoal(target_counts={'mat_x': 30, 'mat_y': 20}, collected_counts={'mat_x': 30, 'mat_y': 5})
            ranked_y_only = selector.select_targets(SelectionContext(player_coord=player, goal=goal_x_done, now_ts=100.0))
            self.assertEqual([c.node_id for c in ranked_y_only], ['n_y'])

            # 全部材料达标 -> 返回空列表与 None
            goal_all_done = CollectionGoal(target_counts={'mat_x': 30, 'mat_y': 20}, collected_counts={'mat_x': 30, 'mat_y': 20})
            self.assertEqual(selector.select_targets(SelectionContext(player_coord=player, goal=goal_all_done, now_ts=100.0)), [])
            self.assertIsNone(selector.select_best_target(SelectionContext(player_coord=player, goal=goal_all_done, now_ts=100.0)))

    def test_utility_cost_tradeoff_and_teleport_acceleration(self) -> None:
        wp_graph = WaypointGraph()
        # 远点旁放置一个未解锁传送点 -> 不应触发加速
        wp_graph.add_node(
            WaypointNode(
                waypoint_id='r1:tp_locked',
                name='未解锁柱',
                region_id='r1',
                coord=WorldCoord('r1', 495.0, 0.0),
                kind='teleport_pillar',
                unlocked=False,
            )
        )

        near_low = ResourceNode('n_near', 'stardust', WorldCoord('r1', 24.0, 0.0), est_qty=1, confidence=0.95)
        far_high = ResourceNode('n_far', 'stardust', WorldCoord('r1', 500.0, 0.0), est_qty=4, confidence=0.95)

        policy = TargetSelectionPolicy(move_speed_world_per_sec=12.0, teleport_overhead_sec=4.0)
        selector = TargetSelector(waypoint_graph=wp_graph, policy=policy)
        goal = CollectionGoal(target_counts={'stardust': 20}, allow_teleport=True)
        ctx = SelectionContext(player_coord=WorldCoord('r1', 0.0, 0.0), goal=goal)

        # 未解锁传送点时，远点需步行 500/12=41.7s -> 近点胜出且无传送建议
        ranked_locked = selector.select_targets(ctx, candidate_nodes=[near_low, far_high])
        self.assertEqual(ranked_locked[0].node_id, 'n_near')
        self.assertIsNone(ranked_locked[1].suggested_teleport_id)

        # 解锁远点旁的传送点 -> 远点耗时骤降至 4.0 + 5/12 = 4.42s，高产出远点反超并附带传送建议
        wp_graph.add_node(
            WaypointNode(
                waypoint_id='r1:tp_unlocked',
                name='已解锁柱',
                region_id='r1',
                coord=WorldCoord('r1', 495.0, 0.0),
                kind='teleport_pillar',
                unlocked=True,
            )
        )
        ranked_unlocked = selector.select_targets(ctx, candidate_nodes=[near_low, far_high])
        self.assertEqual(ranked_unlocked[0].node_id, 'n_far')
        self.assertEqual(ranked_unlocked[0].suggested_teleport_id, 'r1:tp_unlocked')
        self.assertAlmostEqual(ranked_unlocked[0].est_travel_s, 4.0 + 5.0 / 12.0, places=4)

    def test_hysteresis_stability_penalty_and_unavailable_reselection(self) -> None:
        with NavDatabase(':memory:') as db:
            mgr = ResourceManager(db)
            # n_a 距离 100，n_b 距离 94（无滞回时 n_b 评分比 n_a 高约 5%）
            mgr.upsert_node(
                ResourceNode('n_a', 'stardust', WorldCoord('r1', 100.0, 0.0), est_qty=2, confidence=0.90),
                now_ts=100.0,
            )
            mgr.upsert_node(
                ResourceNode('n_b', 'stardust', WorldCoord('r1', 94.0, 0.0), est_qty=2, confidence=0.90),
                now_ts=100.0,
            )

            policy = TargetSelectionPolicy(move_speed_world_per_sec=10.0, hysteresis_bonus_ratio=0.15)
            selector = TargetSelector(resource_manager=mgr, policy=policy)
            goal = CollectionGoal(target_counts={'stardust': 10})
            player = WorldCoord('r1', 0.0, 0.0)

            # 无当前目标时：n_b 略优胜出
            first = selector.select_best_target(SelectionContext(player_coord=player, goal=goal, now_ts=100.0))
            self.assertIsNotNone(first)
            assert first is not None
            self.assertEqual(first.node_id, 'n_b')

            # 当前已锁定 n_a：滞回加成 +15% 覆盖 5% 微差，保持 n_a 不震荡
            sticky = selector.select_best_target(
                SelectionContext(player_coord=player, goal=goal, current_target_id='n_a', now_ts=100.0)
            )
            self.assertIsNotNone(sticky)
            assert sticky is not None
            self.assertEqual(sticky.node_id, 'n_a')
            self.assertIn('hysteresis', sticky.selection_reason)

            # 对 n_a 施加受阻临时降权 -> 即使有滞回也让位给 n_b
            penalized = selector.select_best_target(
                SelectionContext(
                    player_coord=player,
                    goal=goal,
                    current_target_id='n_a',
                    penalized_node_ids={'n_a': 1.0},
                    now_ts=100.0,
                )
            )
            self.assertIsNotNone(penalized)
            assert penalized is not None
            self.assertEqual(penalized.node_id, 'n_b')

            # 在 ResourceManager 中将 n_a 标记为失效 -> 下一帧立即切换至 n_b
            mgr.mark_unavailable('n_a', reason='already_collected', now_ts=105.0, retry_after_sec=300.0)
            after_unavail = selector.select_best_target(
                SelectionContext(player_coord=player, goal=goal, current_target_id='n_a', now_ts=106.0)
            )
            self.assertIsNotNone(after_unavail)
            assert after_unavail is not None
            self.assertEqual(after_unavail.node_id, 'n_b')

            # 再将 n_b 标记为已采集 -> 冷却期内无可用目标，返回 None
            mgr.mark_collected('n_b', actual_yield=2, now_ts=110.0, respawn_seconds=600.0)
            after_collected = selector.select_best_target(
                SelectionContext(player_coord=player, goal=goal, current_target_id='n_b', now_ts=111.0)
            )
            self.assertIsNone(after_collected)


if __name__ == '__main__':
    unittest.main()
