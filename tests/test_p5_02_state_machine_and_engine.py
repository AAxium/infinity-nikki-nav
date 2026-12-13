"""P5-02 单元测试：17 状态动态采集状态机与端到端任务调度引擎（纯离线闭环 + 全 Mock 输入）。"""
from __future__ import annotations

import ast
import ctypes
import math
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Set, Tuple
import unittest

import cv2
import numpy as np

from core.contracts import (
    ConfidenceLevel,
    LocalizationDecision,
    PoseEstimate,
    RecoveryState,
    ResourceNode,
    ResourceStatus,
    WorldCoord,
)
from core.input_ctrl import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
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
)
from core.planner import (
    CollectionGoal,
    DynamicPlanner,
    ReplanConfig,
)
from core.resource import ResourceManager
from core.safety import SafetyGuard, VK_F12
from core.storage import NavDatabase
from core.task import (
    ALLOWED_TRANSITIONS,
    CollectionInteractor,
    CollectionStateMachine,
    CollectionTaskEngine,
    CollectorConfig,
    InvalidStateTransitionError,
    TaskEngineConfig,
    TaskState,
)
from core.vision import CollectibleDetector

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}

EXPECTED_17_STATES = {
    'IDLE',
    'PRECHECK_SAFETY',
    'LOCALIZING',
    'EVALUATING_QUOTA',
    'PLANNING_TARGET',
    'PREPARING_TELEPORT',
    'EXECUTING_TELEPORT',
    'NAVIGATING',
    'RECOVERING_STUCK',
    'RECOVERING_LOCALIZATION',
    'REPLANNING',
    'APPROACHING_COLLECTIBLE',
    'VERIFYING_PRESENCE',
    'INTERACTING_COLLECT',
    'CONFIRMING_COLLECTION',
    'COMPLETED',
    'ABORTED_SAFE',
}


class _MockInputSpy:
    """拦截 Win32 SendInput，记录按键/鼠标事件，绝不向真实系统发送物理按键。"""

    def __init__(self) -> None:
        self.key_events: List[Tuple[int, bool]] = []
        self.mouse_dx_total: int = 0
        self.step_mouse_dx: int = 0

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.key_events.append((int(inp.ki.wScan), bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)))
        elif inp.type == INPUT_MOUSE:
            dx = int(inp.mi.dx)
            self.mouse_dx_total += dx
            self.step_mouse_dx += dx
        return int(n_inputs)

    def consume_step_mouse_dx(self) -> int:
        val = self.step_mouse_dx
        self.step_mouse_dx = 0
        return val

    def key_downs(self, key_name: str) -> int:
        sc = SCAN_CODES[key_name]
        return sum(1 for scan, is_up in self.key_events if scan == sc and not is_up)


def _make_empty_frame() -> np.ndarray:
    return np.full((540, 960, 3), (95, 125, 100), dtype=np.uint8)


def _make_material_frame(material_type: str, with_prompt: bool = True) -> np.ndarray:
    frame = _make_empty_frame()
    if material_type == 'stardust':
        # 紫粉高光星尘 (HSV H~150)
        cv2.circle(frame, (480, 310), 14, (240, 75, 245), -1)
    elif material_type == 'starlight_crystal':
        # 青蓝高光星光结晶 (HSV H~95)
        cv2.circle(frame, (480, 310), 14, (245, 220, 60), -1)
    elif material_type == 'blossoms':
        # 金黄花朵 (HSV H~27)
        cv2.circle(frame, (480, 310), 14, (40, 215, 245), -1)
    if with_prompt:
        cv2.rectangle(frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(frame, (622, 287), (678, 298), (242, 242, 242), -1)
    return frame


def _wrap_deg(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


class _VirtualKinematicWorld:
    """二维运动学仿真器（+x 向东，+y 向南，heading 东=0° 北=+90° 逆时针为正）。"""

    def __init__(
        self,
        region_id: str,
        x: float,
        y: float,
        heading_deg: float,
        keyboard: Win32KeyboardDriver,
        spy: _MockInputSpy,
        walk_speed: float = 5.0,
        sprint_speed: float = 8.0,
        pixels_per_deg: float = 6.0,
    ) -> None:
        self.region_id = region_id
        self.x = float(x)
        self.y = float(y)
        self.heading_deg = _wrap_deg(float(heading_deg))
        self.keyboard = keyboard
        self.spy = spy
        self.walk_speed = walk_speed
        self.sprint_speed = sprint_speed
        self.pixels_per_deg = pixels_per_deg

    def advance(self, dt_sec: float) -> None:
        # dx 与 heading_deg 增量同向（遵循 Win32MouseDriver.turn_yaw 约定）
        dx = self.spy.consume_step_mouse_dx()
        if dx != 0:
            self.heading_deg = _wrap_deg(self.heading_deg + dx / self.pixels_per_deg)

        pressed = self.keyboard.tracker.pressed_keys
        speed = self.sprint_speed if 'SHIFT' in pressed else self.walk_speed
        rad = math.radians(self.heading_deg)
        fwd_x, fwd_y = math.cos(rad), -math.sin(rad)
        right_x, right_y = math.sin(rad), math.cos(rad)

        vx, vy = 0.0, 0.0
        if 'W' in pressed:
            vx += fwd_x * speed
            vy += fwd_y * speed
        if 'S' in pressed:
            vx -= fwd_x * speed * 0.7
            vy -= fwd_y * speed * 0.7
        if 'D' in pressed:
            vx += right_x * speed * 0.7
            vy += right_y * speed * 0.7
        if 'A' in pressed:
            vx -= right_x * speed * 0.7
            vy -= right_y * speed * 0.7

        self.x += vx * dt_sec
        self.y += vy * dt_sec

    def pose_and_decision(self, now_ts: float) -> Tuple[PoseEstimate, LocalizationDecision]:
        pose = PoseEstimate(
            coord=WorldCoord(region_id=self.region_id, x=self.x, y=self.y),
            heading_deg=self.heading_deg,
            confidence_level=ConfidenceLevel.HIGH,
            score=0.95,
            source='sim_kinematics',
            timestamp_monotonic=now_ts,
        )
        decision = LocalizationDecision(
            confidence_level=ConfidenceLevel.HIGH,
            confidence_score=0.95,
            recovery_state=RecoveryState.NORMAL_TRACKING,
            should_halt_movement=False,
            is_pose_trusted=True,
            recommended_action='CONTINUE',
            reason='sim_locked',
        )
        return pose, decision


class P502PurityAstTest(unittest.TestCase):
    """AST 门禁：确保 core/ 全包零禁用依赖。"""

    def test_core_zero_forbidden_imports(self) -> None:
        core_dir = REPO_ROOT / 'core'
        violations = []
        for py_file in sorted(core_dir.rglob('*.py')):
            tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in FORBIDDEN_ROOTS:
                            violations.append((str(py_file.relative_to(REPO_ROOT)), alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in FORBIDDEN_ROOTS:
                        violations.append((str(py_file.relative_to(REPO_ROOT)), node.module))
        self.assertEqual(violations, [], f'core/ 存在禁用导入: {violations}')


class CollectionStateMachineTest(unittest.TestCase):
    """17 状态枚举完备性、合法转移校验与终态全键释放回调测试。"""

    def test_exact_17_states_and_transitions(self) -> None:
        self.assertEqual(len(TaskState), 17)
        self.assertEqual({s.value for s in TaskState}, EXPECTED_17_STATES)
        self.assertEqual(set(ALLOWED_TRANSITIONS.keys()), set(TaskState))

        release_calls = 0

        def _on_release() -> None:
            nonlocal release_calls
            release_calls += 1

        fsm = CollectionStateMachine(
            on_terminal_release=_on_release,
            state_timeouts_sec={TaskState.LOCALIZING: 5.0},
        )
        self.assertEqual(fsm.current_state, TaskState.IDLE)

        # 非法跳跃拦截
        with self.assertRaises(InvalidStateTransitionError):
            fsm.transition_to(TaskState.NAVIGATING, 'illegal_jump', now_ts=1.0)

        # 合法推进并验证超时与终态释放回调
        fsm.transition_to(TaskState.PRECHECK_SAFETY, 'start', now_ts=1.0)
        fsm.transition_to(TaskState.LOCALIZING, 'precheck_ok', now_ts=2.0)
        self.assertFalse(fsm.is_state_timed_out(6.5))
        self.assertTrue(fsm.is_state_timed_out(7.5))

        fsm.transition_to(TaskState.EVALUATING_QUOTA, 'locked', now_ts=3.0)
        fsm.transition_to(TaskState.COMPLETED, 'done', now_ts=4.0)
        self.assertTrue(fsm.is_terminal)
        self.assertEqual(release_calls, 1)
        self.assertEqual(len(fsm.history), 4)

        # 重置后测试 ABORTED_SAFE 同样触发释放回调
        fsm.reset(now_ts=10.0)
        fsm.transition_to(TaskState.PRECHECK_SAFETY, 'restart', now_ts=10.5)
        fsm.transition_to(TaskState.ABORTED_SAFE, 'estop', now_ts=11.0)
        self.assertTrue(fsm.is_terminal)
        self.assertEqual(release_calls, 2)


class CollectionTaskEngineE2ETest(unittest.TestCase):
    """17 状态引擎端到端闭环验证：多材料采集、空点重规划、沿途发现抢占、急停与异常退出。"""

    def _build_env(
        self,
        db: NavDatabase,
        nodes: List[ResourceNode],
        target_counts: Dict[str, int],
        *,
        start_x: float = 10.0,
        start_y: float = 50.0,
        heading_deg: float = 0.0,
        max_unfocused_sec: float = 2.0,
    ):
        region_id = 'wishfield'
        region = RegionDescriptor(
            region_id=region_id,
            name='Wishfield Test',
            base_map_path='',
            image_size=(120, 100),
            bounds=WorldBounds(0.0, 0.0, 120.0, 100.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        registry = RegionRegistry()
        registry.register_region(region, set_active=True)
        terrain = TerrainMap.create_passable_default(region, cell_size_world=5.0, default_terrain=TerrainType.ROAD)

        rm = ResourceManager(db)
        for n in nodes:
            rm.upsert_node(n, now_ts=1.0)

        planner = DynamicPlanner(
            region_registry=registry,
            terrain_maps={region_id: terrain},
            resource_manager=rm,
            db=db,
            replan_config=ReplanConfig(
                off_route_threshold_world=12.0,
                off_route_cooldown_sec=0.5,
            ),
        )

        spy = _MockInputSpy()
        pressed_vks: Set[int] = set()
        guard = SafetyGuard(
            emergency_vks=(VK_F12,),
            key_state_fn=lambda vk: 0x8000 if vk in pressed_vks else 0,
        )
        kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=spy, pixels_per_deg=6.0, sleep_fn=lambda _: None)
        executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)

        follower = PathFollower(
            config=FollowerConfig(
                intermediate_arrival_radius=2.5,
                final_arrival_radius=2.2,
                off_route_threshold_world=12.0,
            ),
            pid_config=PIDConfig(kp=0.8, ki=0.02, kd=0.05, deadband_deg=1.5, max_output_deg=35.0),
        )
        recovery = UnstuckRecoveryController(RecoveryConfig())
        nav = RealtimeNavigationController(
            planner=planner,
            follower=follower,
            recovery=recovery,
            executor=executor,
            db=db,
            config=NavControllerConfig(map_check_cooldown_sec=15.0, max_map_opens_per_task=5),
        )

        detector = CollectibleDetector()
        collector = CollectionInteractor(
            detector=detector,
            executor=executor,
            resource_manager=rm,
            db=db,
            config=CollectorConfig(
                simulated_pickups=True,
                interact_key='F',
                presence_check_frames=2,
                max_interact_attempts=3,
                interact_cooldown_sec=0.1,
            ),
        )

        world = _VirtualKinematicWorld(
            region_id=region_id,
            x=start_x,
            y=start_y,
            heading_deg=heading_deg,
            keyboard=kb,
            spy=spy,
            pixels_per_deg=6.0,
        )

        engine = CollectionTaskEngine(
            planner=planner,
            nav_controller=nav,
            collector=collector,
            collectible_detector=detector,
            resource_manager=rm,
            executor=executor,
            pose_provider=lambda _frame, ts: world.pose_and_decision(ts),
            db=db,
            config=TaskEngineConfig(
                target_counts=dict(target_counts),
                max_task_duration_sec=300.0,
                max_target_duration_sec=60.0,
                max_unfocused_sec=max_unfocused_sec,
                enable_en_route_discovery=True,
                discovery_ahead_world=3.0,
                discovery_min_confidence=0.60,
                discovery_merge_radius=4.0,
            ),
        )
        return engine, world, rm, spy, kb, pressed_vks

    def test_multi_material_closed_loop_with_depleted_replan_and_en_route_discovery(self) -> None:
        """完整闭环：空点判定重规划 + 沿途新发现星光结晶抢占 + 多材料配额达成 COMPLETED。"""
        nodes = [
            # 最近点：到达后模拟“已被采集/空点”，触发 UNAVAILABLE_DEPLETED -> REPLANNING
            ResourceNode(
                node_id='sd_depleted',
                material_type='stardust',
                coord=WorldCoord('wishfield', 22.0, 50.0),
                est_qty=1,
            ),
            # 有效星尘点 1
            ResourceNode(
                node_id='sd_valid_1',
                material_type='stardust',
                coord=WorldCoord('wishfield', 42.0, 50.0),
                est_qty=1,
            ),
            # 有效星尘点 2
            ResourceNode(
                node_id='sd_valid_2',
                material_type='stardust',
                coord=WorldCoord('wishfield', 62.0, 50.0),
                est_qty=1,
            ),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            db = NavDatabase(Path(tmpdir) / 'p5_02_e2e.db')
            try:
                engine, world, rm, spy, kb, _ = self._build_env(
                    db,
                    nodes,
                    target_counts={'stardust': 2, 'starlight_crystal': 1},
                )
                now = 100.0
                dt = 0.1
                engine.start(now_ts=now)

                collected_world_nodes: Set[str] = {'sd_depleted'}
                en_route_crystal_injected = False
                visited_states: Set[TaskState] = {engine.state_machine.current_state}
                last_snap = None

                for _ in range(900):
                    now += dt
                    state = engine.state_machine.current_state
                    active_id = engine._active_target.node_id if engine._active_target else None
                    active_mat = engine._active_target.material_type if engine._active_target else None

                    frame = _make_empty_frame()
                    if state == TaskState.NAVIGATING and (not en_route_crystal_injected) and world.x >= 30.0:
                        # 沿途前方出现未入库的星光结晶，触发 en_route_discovery 抢占
                        frame = _make_material_frame('starlight_crystal', with_prompt=False)
                        en_route_crystal_injected = True
                    elif state in (
                        TaskState.VERIFYING_PRESENCE,
                        TaskState.INTERACTING_COLLECT,
                        TaskState.CONFIRMING_COLLECTION,
                    ) and active_id is not None and active_mat is not None:
                        if active_id not in collected_world_nodes:
                            if state == TaskState.VERIFYING_PRESENCE:
                                frame = _make_material_frame(active_mat, with_prompt=True)
                            else:
                                collected_world_nodes.add(active_id)
                                frame = _make_empty_frame()

                    last_snap = engine.step(frame, is_foreground=True, dt_sec=dt, now_ts=now)
                    visited_states.add(last_snap.state)
                    world.advance(dt)
                    if last_snap.state in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                        break

                assert last_snap is not None
                visited_states.update(h.to_state for h in engine.state_machine.history)
                self.assertEqual(last_snap.state, TaskState.COMPLETED, f'未达成 COMPLETED: {last_snap}')
                self.assertEqual(last_snap.collected_counts, {'stardust': 2, 'starlight_crystal': 1})
                self.assertEqual(last_snap.collections_succeeded, 3)
                self.assertEqual(last_snap.collections_depleted, 1)
                self.assertGreaterEqual(last_snap.discovered_nodes_count, 1)
                self.assertGreaterEqual(last_snap.replan_count, 2)
                self.assertEqual(kb.tracker.pressed_keys, set(), '终态必须释放全部按键')

                for expected_state in (
                    TaskState.PRECHECK_SAFETY,
                    TaskState.LOCALIZING,
                    TaskState.EVALUATING_QUOTA,
                    TaskState.PLANNING_TARGET,
                    TaskState.NAVIGATING,
                    TaskState.REPLANNING,
                    TaskState.APPROACHING_COLLECTIBLE,
                    TaskState.VERIFYING_PRESENCE,
                    TaskState.INTERACTING_COLLECT,
                    TaskState.CONFIRMING_COLLECTION,
                    TaskState.COMPLETED,
                ):
                    self.assertIn(expected_state, visited_states, f'缺少状态转移路径: {expected_state}')

                depleted_node = rm.get_node('sd_depleted')
                self.assertIsNotNone(depleted_node)
                assert depleted_node is not None
                self.assertEqual(depleted_node.status, ResourceStatus.UNAVAILABLE)
                logs = db.list_collection_logs(limit=20)
                confirmed_logs = [row for row in logs if int(row['success']) == 1]
                self.assertEqual(len(confirmed_logs), 3)
            finally:
                db.close()

    def test_estop_during_navigation_aborts_immediately_and_releases_all_keys(self) -> None:
        """急停熔断测试：NAVIGATING 按键移动期间注入 F12，单步立即进入 ABORTED_SAFE 且零粘滞按键。"""
        nodes = [
            ResourceNode(
                node_id='sd_far',
                material_type='stardust',
                coord=WorldCoord('wishfield', 85.0, 50.0),
                est_qty=1,
            ),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            db = NavDatabase(Path(tmpdir) / 'p5_02_estop.db')
            try:
                engine, world, _, _, kb, pressed_vks = self._build_env(
                    db, nodes, target_counts={'stardust': 1}
                )
                now = 10.0
                dt = 0.1
                engine.start(now_ts=now)

                for _ in range(10):
                    now += dt
                    snap = engine.step(_make_empty_frame(), is_foreground=True, dt_sec=dt, now_ts=now)
                    world.advance(dt)
                    if snap.state == TaskState.NAVIGATING and 'W' in kb.tracker.pressed_keys:
                        break
                self.assertEqual(engine.state_machine.current_state, TaskState.NAVIGATING)
                self.assertIn('W', kb.tracker.pressed_keys)

                pressed_vks.add(VK_F12)
                now += dt
                abort_snap = engine.step(_make_empty_frame(), is_foreground=True, dt_sec=dt, now_ts=now)
                self.assertEqual(abort_snap.state, TaskState.ABORTED_SAFE)
                self.assertTrue(abort_snap.exit_reason.startswith('estop:'))
                self.assertEqual(kb.tracker.pressed_keys, set(), '急停后必须零粘滞按键')
            finally:
                db.close()

    def test_unfocused_timeout_and_no_reachable_targets_safe_abort(self) -> None:
        """后台失焦超时与无可达资源点均安全进入 ABORTED_SAFE，不发生死循环。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            db = NavDatabase(Path(tmpdir) / 'p5_02_abort.db')
            try:
                # 场景 1：无任何可用资源点 -> NO_REACHABLE_TARGETS 安全退出
                engine_empty, _, _, _, kb_empty, _ = self._build_env(
                    db, nodes=[], target_counts={'stardust': 1}
                )
                now = 0.0
                engine_empty.start(now_ts=now)
                snap = None
                for _ in range(10):
                    now += 0.1
                    snap = engine_empty.step(_make_empty_frame(), is_foreground=True, dt_sec=0.1, now_ts=now)
                    if snap.state == TaskState.ABORTED_SAFE:
                        break
                assert snap is not None
                self.assertEqual(snap.state, TaskState.ABORTED_SAFE)
                self.assertEqual(snap.exit_reason, 'NO_REACHABLE_TARGETS')
                self.assertEqual(kb_empty.tracker.pressed_keys, set())

                # 场景 2：持续失焦超过 max_unfocused_sec -> window_unfocused_timeout 安全退出
                engine_focus, _, _, _, kb_focus, _ = self._build_env(
                    db,
                    nodes=[ResourceNode('sd_1', 'stardust', WorldCoord('wishfield', 50.0, 50.0))],
                    target_counts={'stardust': 1},
                    max_unfocused_sec=0.5,
                )
                now = 0.0
                engine_focus.start(now_ts=now)
                snap_f = None
                for _ in range(10):
                    now += 0.2
                    snap_f = engine_focus.step(_make_empty_frame(), is_foreground=False, dt_sec=0.2, now_ts=now)
                    if snap_f.state == TaskState.ABORTED_SAFE:
                        break
                assert snap_f is not None
                self.assertEqual(snap_f.state, TaskState.ABORTED_SAFE)
                self.assertEqual(snap_f.exit_reason, 'window_unfocused_timeout')
                self.assertEqual(kb_focus.tracker.pressed_keys, set())
            finally:
                db.close()


if __name__ == '__main__':
    unittest.main()
