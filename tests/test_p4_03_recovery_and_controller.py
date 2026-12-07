"""P4-03 单元测试：四级卡死脱困、障碍自动注入绕路、偏航实时重规划与大地图单次限流（全 Mock，零物理输入）。"""
from __future__ import annotations

import ast
import ctypes
import math
from pathlib import Path
from typing import Any, List, Tuple
import unittest

from core.contracts import (
    ConfidenceLevel,
    LocalizationDecision,
    PoseEstimate,
    RecoveryState,
    ResourceNode,
    WorldCoord,
)
from core.input_ctrl import (
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    SCAN_CODES,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.mapping import (
    CoordinateTransform,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WorldBounds,
)
from core.movement import (
    FollowerConfig,
    NavControllerConfig,
    PIDConfig,
    PathFollower,
    RealtimeNavigationController,
    RecoveryConfig,
    UnstuckRecoveryController,
    UnstuckTier,
    normalize_angle_deg,
)
from core.planner import CollectionGoal, DynamicPlanner, ReplanConfig
from core.resource import ResourceManager
from core.safety import SafetyGuard
from core.storage import NavDatabase

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class _MockSendInputSpy:
    """无害记录所有模拟 SendInput 键盘事件（绝不发送真实物理输入）。"""

    def __init__(self) -> None:
        self.key_events: List[Tuple[int, bool]] = []  # (scan_code, is_key_up)

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            is_up = bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)
            self.key_events.append((int(inp.ki.wScan), is_up))
        return int(n_inputs)

    def count_key_downs(self, key_name: str) -> int:
        sc = SCAN_CODES[key_name]
        return sum(1 for scan, is_up in self.key_events if scan == sc and not is_up)


def _build_controller_env(db: NavDatabase, spy: _MockSendInputSpy):
    region = RegionDescriptor(
        region_id='r1',
        name='导航测试区',
        base_map_path='',
        image_size=(200, 200),
        bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
        transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
    )
    registry = RegionRegistry()
    registry.register_region(region, set_active=True)
    tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
    mgr = ResourceManager(db)
    planner = DynamicPlanner(
        region_registry=registry,
        terrain_maps={'r1': tmap},
        resource_manager=mgr,
        db=db,
        replan_config=ReplanConfig(off_route_threshold_world=6.0, off_route_cooldown_sec=0.5),
    )
    follower = PathFollower(
        config=FollowerConfig(
            intermediate_arrival_radius=2.0,
            final_arrival_radius=1.5,
            off_route_threshold_world=6.0,
        ),
        pid_config=PIDConfig(kp=0.8, ki=0.02, kd=0.05, deadband_deg=1.5, max_output_deg=35.0),
    )
    recovery = UnstuckRecoveryController(
        config=RecoveryConfig(
            stall_window_sec=0.4,
            min_progress_world=0.5,
            tier_attempt_duration_sec=0.4,
            obstacle_ahead_distance=20.0,
            obstacle_radius_world=12.0,
        )
    )
    guard = SafetyGuard(key_state_fn=lambda _: 0)
    kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
    mouse = Win32MouseDriver(send_input_fn=spy, pixels_per_deg=6.0, sleep_fn=lambda _: None)
    executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)
    controller = RealtimeNavigationController(
        planner=planner,
        follower=follower,
        recovery=recovery,
        executor=executor,
        db=db,
        config=NavControllerConfig(map_check_cooldown_sec=15.0, max_map_opens_per_task=5),
    )
    return controller, mgr, tmap, kb, executor


class P403PurityAstTest(unittest.TestCase):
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


class RecoveryAndControllerTest(unittest.TestCase):
    """四级卡死脱困、障碍自动绕路、偏航实时重规划与失锁开图限流测试。"""

    def test_four_tier_unstuck_escalation_and_dynamic_detour(self) -> None:
        spy = _MockSendInputSpy()
        with NavDatabase(':memory:') as db:
            ctrl, mgr, tmap, _, _ = _build_controller_env(db, spy)
            mgr.upsert_node(
                ResourceNode('n_goal', 'stardust', WorldCoord('r1', 125.0, 55.0), est_qty=1, confidence=0.95),
                now_ts=100.0,
            )
            goal = CollectionGoal(target_counts={'stardust': 3})
            stuck_pose = PoseEstimate(
                coord=WorldCoord('r1', 35.0, 55.0),
                heading_deg=0.0,
                confidence_level=ConfidenceLevel.HIGH,
                score=0.95,
            )
            ok_decision = LocalizationDecision(
                confidence_level=ConfidenceLevel.HIGH,
                confidence_score=0.95,
                recovery_state=RecoveryState.NORMAL_TRACKING,
                should_halt_movement=False,
                is_pose_trusted=True,
                recommended_action='CONTINUE',
            )

            seen_tiers: List[UnstuckTier] = []
            replanned_on_tier4 = False
            dt = 0.2
            t = 100.0
            for _ in range(25):
                res = ctrl.step(stuck_pose, ok_decision, goal, is_foreground=True, dt_sec=dt, now_ts=t)
                if res.recovery_output is not None and res.recovery_output.tier != UnstuckTier.NONE:
                    if not seen_tiers or seen_tiers[-1] != res.recovery_output.tier:
                        seen_tiers.append(res.recovery_output.tier)
                if res.status == 'REPLANNED' and res.recovery_output and res.recovery_output.tier == UnstuckTier.TIER4_BLOCKED_ESCALATE:
                    replanned_on_tier4 = True
                    break
                t += dt

            # 严格按四级递进升级
            self.assertEqual(
                seen_tiers,
                [
                    UnstuckTier.TIER1_JUMP,
                    UnstuckTier.TIER2_STRAFE,
                    UnstuckTier.TIER3_BACKOFF,
                    UnstuckTier.TIER4_BLOCKED_ESCALATE,
                ],
            )
            self.assertTrue(replanned_on_tier4)
            # 验证 SPACE / 侧移(A或D) / 后退(S) 均已被实际派发
            self.assertGreaterEqual(spy.count_key_downs('SPACE'), 1)
            self.assertGreaterEqual(spy.count_key_downs('A') + spy.count_key_downs('D'), 1)
            self.assertGreaterEqual(spy.count_key_downs('S'), 1)
            # 验证 Tier-4 自动在前方注册了硬阻断障碍并生成绕行路径（> 2 个航点）
            self.assertEqual(len(tmap.list_dynamic_obstacles()), 1)
            self.assertEqual(len(db.list_obstacle_hotspots(region_id='r1')), 1)
            self.assertIsNotNone(ctrl.active_path)
            assert ctrl.active_path is not None
            self.assertGreater(len(ctrl.active_path.waypoints), 2)
            self.assertGreaterEqual(ctrl.telemetry.replan_count, 1)

    def test_off_route_realtime_replan_and_closed_loop_arrival(self) -> None:
        spy = _MockSendInputSpy()
        with NavDatabase(':memory:') as db:
            ctrl, mgr, _, _, _ = _build_controller_env(db, spy)
            mgr.upsert_node(
                ResourceNode('n_target', 'stardust', WorldCoord('r1', 95.0, 55.0), est_qty=1, confidence=0.95),
                now_ts=200.0,
            )
            goal = CollectionGoal(target_counts={'stardust': 1})
            ok_decision = LocalizationDecision(
                confidence_level=ConfidenceLevel.HIGH,
                confidence_score=0.95,
                recovery_state=RecoveryState.NORMAL_TRACKING,
                should_halt_movement=False,
                is_pose_trusted=True,
                recommended_action='CONTINUE',
            )

            x, y, heading = 15.0, 55.0, 0.0
            dt = 0.1
            t = 200.0
            injected_off_route = False
            arrived = False

            for step_idx in range(300):
                # 行进到第 15 步时人为将角色平移至航线外侧 25 世界单位，触发 OFF_ROUTE 重规划
                if step_idx == 15 and not injected_off_route:
                    y += 25.0
                    injected_off_route = True

                pose = PoseEstimate(
                    coord=WorldCoord('r1', x, y),
                    heading_deg=heading,
                    confidence_level=ConfidenceLevel.HIGH,
                    score=0.95,
                    timestamp_monotonic=t,
                )
                res = ctrl.step(pose, ok_decision, goal, is_foreground=True, dt_sec=dt, now_ts=t)
                if res.status == 'ARRIVED':
                    arrived = True
                    break

                # 2D 运动学积分更新位置与朝向
                heading = normalize_angle_deg(heading + res.command.yaw_delta_deg)
                if res.command.move_vec[1] > 0.1:
                    speed = 12.0 if res.command.sprint else 7.0
                    rad = math.radians(heading)
                    x += speed * math.cos(rad) * dt
                    y -= speed * math.sin(rad) * dt
                t += dt

            self.assertTrue(arrived, f'偏航重规划后未收敛到达，最终=({x:.2f}, {y:.2f})')
            self.assertGreaterEqual(ctrl.telemetry.replan_count, 1)
            self.assertEqual(ctrl.telemetry.arrived_count, 1)

    def test_lost_confidence_halt_and_single_map_check_rate_limit(self) -> None:
        spy = _MockSendInputSpy()
        with NavDatabase(':memory:') as db:
            ctrl, mgr, _, kb, _ = _build_controller_env(db, spy)
            mgr.upsert_node(
                ResourceNode('n_1', 'stardust', WorldCoord('r1', 95.0, 55.0), est_qty=1, confidence=0.95),
                now_ts=300.0,
            )
            goal = CollectionGoal(target_counts={'stardust': 3})

            # 先正常行进 1 帧，确保 W+SHIFT 已按下
            pose_ok = PoseEstimate(
                coord=WorldCoord('r1', 15.0, 55.0),
                heading_deg=0.0,
                confidence_level=ConfidenceLevel.HIGH,
                score=0.95,
            )
            dec_ok = LocalizationDecision(
                confidence_level=ConfidenceLevel.HIGH,
                confidence_score=0.95,
                recovery_state=RecoveryState.NORMAL_TRACKING,
                should_halt_movement=False,
                is_pose_trusted=True,
                recommended_action='CONTINUE',
            )
            r0 = ctrl.step(pose_ok, dec_ok, goal, is_foreground=True, dt_sec=0.1, now_ts=300.0)
            self.assertEqual(r0.status, 'NAVIGATING')
            self.assertIn('W', kb.pressed_keys)

            # 连续注入 5 帧 LOST + REQUEST_SINGLE_MAP_CHECK（均在 15s 冷却期内）
            spy.key_events.clear()
            pose_lost = PoseEstimate(
                coord=None,
                heading_deg=None,
                confidence_level=ConfidenceLevel.LOST,
                score=0.0,
            )
            dec_map = LocalizationDecision(
                confidence_level=ConfidenceLevel.LOST,
                confidence_score=0.0,
                recovery_state=RecoveryState.MAP_CHECK_REQUESTED,
                should_halt_movement=True,
                is_pose_trusted=False,
                recommended_action='REQUEST_SINGLE_MAP_CHECK',
            )
            statuses = []
            for i in range(5):
                ri = ctrl.step(pose_lost, dec_map, goal, is_foreground=True, dt_sec=0.5, now_ts=301.0 + i * 0.5)
                statuses.append(ri.status)
                self.assertEqual(kb.pressed_keys, set())
                self.assertEqual(ri.command.move_vec, (0.0, 0.0))

            # 首帧触发 1 次受控按 M，后续 4 帧全部受冷却抑制
            self.assertEqual(statuses[0], 'MAP_CHECK_TRIGGERED')
            self.assertEqual(statuses[1:], ['HALTED_LOW_CONFIDENCE'] * 4)
            self.assertEqual(ctrl.telemetry.map_open_count, 1)
            self.assertEqual(spy.count_key_downs('M'), 1)
            self.assertEqual(spy.count_key_downs('W'), 0)


if __name__ == '__main__':
    unittest.main()
