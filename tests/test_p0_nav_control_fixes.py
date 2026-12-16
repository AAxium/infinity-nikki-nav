"""Batch 1 P0 导航与控制修复回归测试（零物理键鼠输入、零禁用依赖）。

覆盖：
  - P0-1: 实机/仿真转向符号统一（yaw_output_sign=-1.0 + UE5 右正鼠标物理）及 v34_nav_params.json 前置透传
  - P0-2: 实机默认禁传送与禁盲按 M、PATH_ONLY 偏航禁传送、OFF_ROUTE 冷却防饥饿死锁
  - P0-3: 3 级脱困 Stage-2 后退抑制早退、Stage-3 冷却/动态障碍/换点全链路、RECOVERING_STUCK ARRIVED 与超时处理
  - P0-4/P0-5: 区域 _manifest.json origin/world_width/world_height + 非 ASCII 底图读取、实机自动选区剔除占位 wishfield 与 CLI 预校验
"""
from __future__ import annotations

import ast
import atexit
import ctypes
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, List, Tuple
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import AppRuntimeConfig, AutonomousCollectorApp, _DryRunInputBus, _DryRunKinematicSim  # noqa: E402
from core.contracts import (  # noqa: E402
    ConfidenceLevel,
    LocalizationDecision,
    PoseEstimate,
    RecoveryState,
    ResourceNode,
    ResourceStatus,
    WorldCoord,
)
from core.input_ctrl import (  # noqa: E402
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_KEYUP,
    SCAN_CODES,
    SafeInputExecutor,
    SerialHIDMouseDriver,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.mapping import (  # noqa: E402
    CoordinateTransform,
    DynamicObstacle,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WaypointGraph,
    WaypointNode,
    WorldBounds,
)
from core.movement import (  # noqa: E402
    FollowerConfig,
    NavControllerConfig,
    PIDConfig,
    PathFollower,
    RealtimeNavigationController,
    RecoveryConfig,
    UnstuckRecoveryController,
    UnstuckTier,
)
from core.planner import (  # noqa: E402
    CollectionGoal,
    DynamicPlanner,
    ReplanConfig,
    ReplanTrigger,
)
from core.resource import ResourceManager  # noqa: E402
from core.safety import SafetyGuard, VK_F12  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.task import (  # noqa: E402
    ALLOWED_TRANSITIONS,
    CollectionInteractor,
    CollectionTaskEngine,
    CollectorConfig,
    TaskEngineConfig,
    TaskState,
)
from core.vision import CollectibleDetector  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class _MockInputSpy:
    """拦截 SendInput 并记录键鼠事件，绝不发送真实硬件输入。"""

    def __init__(self) -> None:
        self.key_events: List[Tuple[int, bool]] = []
        self.mouse_dx_events: List[int] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.key_events.append((int(inp.ki.wScan), bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)))
        elif inp.type == INPUT_MOUSE:
            self.mouse_dx_events.append(int(inp.mi.dx))
        return int(n_inputs)

    def key_downs(self, key_name: str) -> int:
        sc = SCAN_CODES[key_name]
        return sum(1 for scan, is_up in self.key_events if scan == sc and not is_up)


def _ok_decision() -> LocalizationDecision:
    return LocalizationDecision(
        confidence_level=ConfidenceLevel.HIGH,
        confidence_score=0.95,
        recovery_state=RecoveryState.NORMAL_TRACKING,
        should_halt_movement=False,
        is_pose_trusted=True,
        recommended_action='CONTINUE',
        reason='ok',
    )


def _make_distinct_map_img(seed: int, w: int = 400, h: int = 300) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), (100, 120, 110), dtype=np.uint8)
    for _ in range(80):
        cx = int(rng.integers(20, w - 20))
        cy = int(rng.integers(20, h - 20))
        r = int(rng.integers(8, 30))
        col = (int(rng.integers(40, 220)), int(rng.integers(40, 220)), int(rng.integers(40, 220)))
        cv2.circle(img, (cx, cy), r, col, -1)
    return img


class P0NavControlPurityAstTest(unittest.TestCase):
    """AST 零禁用依赖门禁。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py'))) + [
            REPO_ROOT / 'start_nav.py',
            Path(__file__).resolve(),
        ]
        violations: List[Tuple[str, str]] = []
        for py_file in targets:
            tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in FORBIDDEN_ROOTS:
                            violations.append((str(py_file.relative_to(REPO_ROOT)), alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in FORBIDDEN_ROOTS:
                        violations.append((str(py_file.relative_to(REPO_ROOT)), node.module))
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')


class P01SteeringSignAndNavParamsTest(unittest.TestCase):
    """P0-1: 实机/干跑转向符号一致（UE5 右正鼠标物理）与 v34_nav_params.json 驱动透传。"""

    def test_dry_run_sim_and_follower_match_ue5_mouse_sign_left_and_right(self) -> None:
        bus = _DryRunInputBus()
        kb = Win32KeyboardDriver(send_input_fn=bus, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=bus, pixels_per_deg=6.0, sleep_fn=lambda _: None)
        sim = _DryRunKinematicSim('r1', 0.0, 0.0, keyboard=kb, bus=bus, pixels_per_deg=6.0)

        # 负 dx（鼠标向左）应使 CCW-positive heading_deg 增大（逆时针左转）
        mouse.move_relative(-60, 0)
        sim.advance(0.1)
        self.assertAlmostEqual(sim.heading_deg, 10.0, places=5)

        # 正 dx（鼠标向右）应使 CCW-positive heading_deg 减小（顺时针右转）
        mouse.move_relative(120, 0)
        sim.advance(0.1)
        self.assertAlmostEqual(sim.heading_deg, -10.0, places=5)

        # 在 AutonomousCollectorApp dry_run 中，目标在左（正北 -y）与右（正南 +y）均能正确左/右转并闭环到达
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            learned = tmp / 'learned.json'
            learned.write_text(
                json.dumps(
                    {
                        'schema_version': 'learned_world_v1',
                        'region_id': 'wishfield',
                        'resources': [
                            {'node_id': 'left_node', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': 100.0, 'y': -40.0, 'est_qty': 1, 'confidence': 0.95},
                            {'node_id': 'right_node', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': 125.0, 'y': 30.0, 'est_qty': 1, 'confidence': 0.95},
                        ],
                    }
                ),
                encoding='utf-8',
            )
            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=REPO_ROOT / 'maps' / 'wishfield',
                maps_root=None,
                learned_world_json=learned,
                region_id='wishfield',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=True,
            )
            with AutonomousCollectorApp(cfg) as app:
                assert app._nav_controller is not None
                self.assertEqual(app._nav_controller._follower.config.yaw_output_sign, -1.0)
                app.start_collection({'stardust': 2}, now_ts=0.0)
                assert app._dry_run_sim is not None
                # 起始在 (100, 0) 朝正东 0°，left_node 在正北 (100, -40) 即左侧 +90°
                app._dry_run_sim.x = 100.0
                app._dry_run_sim.y = 0.0
                app._dry_run_sim.heading_deg = 0.0
                saw_left_turn = False
                snap = app.engine._snapshot(0.0)
                for _ in range(400):
                    snap = app.tick(dt_sec=0.1)
                    if app._dry_run_sim.heading_deg > 10.0:
                        saw_left_turn = True
                    if snap.state in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                        break
                self.assertTrue(saw_left_turn, '目标在左侧时应发出负 dx 使 heading_deg 向正北递增')
                self.assertEqual(snap.state, TaskState.COMPLETED)
                self.assertEqual(snap.collected_counts, {'stardust': 2})

    def test_live_app_loads_nav_params_before_mouse_drivers_and_sets_negative_yaw_sign(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            rdir = tmp / 'maps' / 'stoneville'
            rdir.mkdir(parents=True, exist_ok=True)
            img = _make_distinct_map_img(seed=101, w=512, h=512)
            cv2.imencode('.png', img)[1].tofile(str(rdir / '_map-frame.png'))
            (rdir / '_manifest.json').write_text(
                json.dumps(
                    {
                        'region_id': 'stoneville',
                        'width': 512,
                        'height': 512,
                        'world_width': 512,
                        'world_height': 512,
                        'origin': [256.0, 256.0],
                        'file': '_map-frame.png',
                    }
                ),
                encoding='utf-8',
            )
            params_path = tmp / 'custom_nav_params.json'
            params_path.write_text(
                json.dumps(
                    {
                        'pid_damping_and_recovery': {
                            'heading_deadzone_deg': 5.0,
                            'max_steer_dx': 72.0,
                            'pixels_per_deg': 7.5,
                            'max_slew_rate_deg_per_step': 11.0,
                            'turn_in_place_threshold_deg': 50.0,
                            'stuck_window_sec': 2.0,
                            'stuck_min_displacement_world': 2.5,
                            'tier1_jump_observe_sec': 1.2,
                            'tier2_backoff_sec': 0.4,
                            'tier2_strafe_sec': 0.7,
                            'tier3_target_cooldown_sec': 150.0,
                        }
                    }
                ),
                encoding='utf-8',
            )

            for backend in ('scancode', 'dev_compat', 'hwnd_msg', 'serial_hid'):
                cfg = AppRuntimeConfig(
                    db_path=Path(':memory:'),
                    map_dir=rdir,
                    maps_root=tmp / 'maps',
                    learned_world_json=None,
                    region_id='stoneville',
                    telemetry_path=None,
                    control_inbox_path=None,
                    dry_run=False,
                    enable_hotkey_monitor=False,
                    input_backend=backend,
                    serial_port='COM9',
                    nav_params_path=params_path,
                )
                with AutonomousCollectorApp(cfg) as app:
                    assert app._nav_controller is not None
                    self.assertEqual(app._nav_controller._follower.config.yaw_output_sign, -1.0)
                    self.assertAlmostEqual(app._pixels_per_deg, 7.5)
                    self.assertAlmostEqual(app._nav_controller._recovery.config.recovery_progress_world, 2.5)
                    if isinstance(app._mouse, SerialHIDMouseDriver):
                        self.assertAlmostEqual(app._mouse._pixels_per_deg, 7.5)
                        self.assertEqual(app._mouse._max_step_pixels, 72)
                        atexit.unregister(app._keyboard.release_all)
                    else:
                        self.assertAlmostEqual(app._mouse.pixels_per_deg, 7.5)
                        self.assertEqual(app._mouse.max_step_pixels, 72)


class P02TeleportAndOffRouteDeadlockTest(unittest.TestCase):
    """P0-2: 实机默认禁传送与禁盲按 M、PATH_ONLY 强制步行、OFF_ROUTE 冷却防饥饿死锁。"""

    def test_live_app_disables_teleport_by_default_and_blocks_blind_map_tap(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            rdir = tmp / 'maps' / 'stoneville'
            rdir.mkdir(parents=True, exist_ok=True)
            img = _make_distinct_map_img(seed=202, w=600, h=600)
            cv2.imencode('.png', img)[1].tofile(str(rdir / '_map-frame.png'))
            (rdir / '_manifest.json').write_text(
                json.dumps(
                    {
                        'region_id': 'stoneville',
                        'width': 600,
                        'height': 600,
                        'world_width': 600,
                        'world_height': 600,
                        'origin': [300.0, 300.0],
                        'file': '_map-frame.png',
                    }
                ),
                encoding='utf-8',
            )
            (rdir / '_stations.json').write_text(
                json.dumps({'远端传送柱': [200.0, 0.0]}, ensure_ascii=False),
                encoding='utf-8',
            )
            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=tmp / 'maps',
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=False,
                enable_hotkey_monitor=False,
                assist_mode=True,  # 用 noop SendInput 避免实机输入依赖，同时走完整 live NavControllerConfig
            )
            with AutonomousCollectorApp(cfg) as app:
                app.resource_manager.upsert_node(
                    ResourceNode('far_sd', 'stardust', WorldCoord('stoneville', 210.0, 0.0), est_qty=1, confidence=0.95),
                    now_ts=1.0,
                )
                app.start_collection({'stardust': 1}, now_ts=1.0)
                self.assertFalse(app.engine.goal.allow_teleport)

                assert app._planner is not None and app._nav_controller is not None
                plan = app._planner.plan_next(WorldCoord('stoneville', -200.0, 0.0), app.engine.goal, now_ts=2.0)
                self.assertTrue(plan.has_plan)
                assert plan.planned_path is not None
                self.assertIsNone(plan.planned_path.via_teleport_id)

                # 注入 REQUEST_SINGLE_MAP_CHECK 时，实机配置严禁盲按 M 键
                self.assertFalse(app._nav_controller._config.enable_map_check_tap)
                self.assertFalse(app._nav_controller._config.enable_teleport_map_tap)
                self.assertEqual(app._nav_controller._config.max_map_opens_per_task, 0)
                pose_lost = PoseEstimate(coord=None, heading_deg=None, confidence_level=ConfidenceLevel.LOST, score=0.0)
                dec_map = LocalizationDecision(
                    confidence_level=ConfidenceLevel.LOST,
                    confidence_score=0.0,
                    recovery_state=RecoveryState.MAP_CHECK_REQUESTED,
                    should_halt_movement=True,
                    is_pose_trusted=False,
                    recommended_action='REQUEST_SINGLE_MAP_CHECK',
                )
                res = app._nav_controller.step(pose_lost, dec_map, app.engine.goal, is_foreground=True, dt_sec=0.1, now_ts=5.0)
                self.assertEqual(res.status, 'HALTED_LOW_CONFIDENCE')
                self.assertFalse(res.map_opened)
                self.assertEqual(app._nav_controller.telemetry.map_open_count, 0)

    def test_path_only_off_route_forces_walk_from_player_even_when_goal_allows_teleport(self) -> None:
        region = RegionDescriptor(
            region_id='r1',
            name='r1',
            base_map_path='',
            image_size=(600, 600),
            bounds=WorldBounds(0.0, 0.0, 600.0, 600.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        reg = RegionRegistry()
        reg.register_region(region, set_active=True)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
        wp_graph = WaypointGraph()
        wp_graph.add_node(
            WaypointNode(
                waypoint_id='r1:tp_near_goal',
                name='tp',
                region_id='r1',
                coord=WorldCoord('r1', 490.0, 50.0),
                kind='teleport_pillar',
                unlocked=True,
                teleport_cost_sec=2.0,
            )
        )
        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            rm.upsert_node(
                ResourceNode('n_far', 'stardust', WorldCoord('r1', 510.0, 50.0), est_qty=1, confidence=0.95),
                now_ts=10.0,
            )
            planner = DynamicPlanner(
                region_registry=reg,
                terrain_maps={'r1': tmap},
                waypoint_graph=wp_graph,
                resource_manager=rm,
                db=db,
                replan_config=ReplanConfig(off_route_threshold_world=10.0, off_route_cooldown_sec=0.5),
            )
            goal = CollectionGoal(target_counts={'stardust': 1}, allow_teleport=True)
            init = planner.plan_next(WorldCoord('r1', 20.0, 50.0), goal, now_ts=10.0)
            self.assertTrue(init.has_plan)
            assert init.selected_target is not None and init.planned_path is not None
            # 初始规划允许传送
            self.assertEqual(init.planned_path.via_teleport_id, 'r1:tp_near_goal')

            # OFF_ROUTE PATH_ONLY 必须强制 allow_teleport=False，从 player_coord 生成步行路径
            deviated = WorldCoord('r1', 20.0, 90.0)
            off = planner.plan_next(
                deviated,
                goal,
                current_target=init.selected_target,
                current_path=init.planned_path,
                trigger=ReplanTrigger.OFF_ROUTE,
                now_ts=20.0,
                last_replan_ts=10.0,
            )
            self.assertTrue(off.has_plan)
            assert off.planned_path is not None and off.path_result is not None
            self.assertEqual(off.path_result.mode, 'WALK')
            self.assertIsNone(off.planned_path.via_teleport_id)
            self.assertAlmostEqual(off.planned_path.waypoints[0].x, 20.0)
            self.assertAlmostEqual(off.planned_path.waypoints[0].y, 90.0)

    def test_off_route_cooldown_does_not_reset_last_replan_ts_or_thrash(self) -> None:
        region = RegionDescriptor(
            region_id='r1',
            name='r1',
            base_map_path='',
            image_size=(300, 300),
            bounds=WorldBounds(0.0, 0.0, 300.0, 300.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        reg = RegionRegistry()
        reg.register_region(region, set_active=True)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)

        spy = _MockInputSpy()
        guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False)
        kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=spy, pixels_per_deg=6.0, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            rm.upsert_node(
                ResourceNode('n1', 'stardust', WorldCoord('r1', 200.0, 50.0), est_qty=1, confidence=0.95),
                now_ts=10.0,
            )
            planner = DynamicPlanner(
                region_registry=reg,
                terrain_maps={'r1': tmap},
                resource_manager=rm,
                db=db,
                replan_config=ReplanConfig(off_route_threshold_world=12.0, off_route_cooldown_sec=1.0),
            )
            ctrl = RealtimeNavigationController(
                planner=planner,
                follower=PathFollower(config=FollowerConfig(off_route_threshold_world=12.0)),
                recovery=UnstuckRecoveryController(RecoveryConfig()),
                executor=exe,
                db=db,
            )
            goal = CollectionGoal(target_counts={'stardust': 1}, allow_teleport=False)
            dec = _ok_decision()

            # t=10.0 初始规划
            p0 = PoseEstimate(coord=WorldCoord('r1', 20.0, 50.0), heading_deg=0.0, confidence_level=ConfidenceLevel.HIGH, score=0.95)
            ctrl.step(p0, dec, goal, dt_sec=0.1, now_ts=10.0)
            # t=10.0 模拟刚完成一次重规划（_last_replan_ts = 10.0）
            ctrl._last_replan_ts = 10.0
            plan_id_before = ctrl.active_path.plan_id
            replan_count_before = ctrl.telemetry.replan_count

            # t=10.1..10.9 连续处于偏航状态（冷却 1.0s 未到期），不应重置 _last_replan_ts 或疯狂递增 replan_count
            p_off = PoseEstimate(coord=WorldCoord('r1', 40.0, 85.0), heading_deg=0.0, confidence_level=ConfidenceLevel.HIGH, score=0.95)
            for i in range(1, 10):
                t = 10.0 + i * 0.1
                res = ctrl.step(p_off, dec, goal, dt_sec=0.1, now_ts=t)
                self.assertEqual(res.status, 'NAVIGATING', f'冷却期不应反复返回 REPLANNED: t={t}')
                self.assertFalse(res.replan_triggered)
                self.assertAlmostEqual(ctrl._last_replan_ts, 10.0, places=6)
                self.assertEqual(ctrl.telemetry.replan_count, replan_count_before)
                self.assertEqual(ctrl.active_path.plan_id, plan_id_before)

            # t=11.0 冷却刚好到期 -> 立即完成重规划，生成从偏航位置出发的新路径
            res_after = ctrl.step(p_off, dec, goal, dt_sec=0.1, now_ts=11.0)
            self.assertEqual(res_after.status, 'REPLANNED')
            self.assertTrue(res_after.replan_triggered)
            self.assertAlmostEqual(ctrl._last_replan_ts, 11.0, places=6)
            self.assertEqual(ctrl.telemetry.replan_count, replan_count_before + 1)
            self.assertNotEqual(ctrl.active_path.plan_id, plan_id_before)
            self.assertAlmostEqual(ctrl.active_path.waypoints[0].y, 85.0)


class P03StuckRecoveryEndToEndTest(unittest.TestCase):
    """P0-3: 3 级脱困全链路（后退抑早退、Stage-3 冷却+障碍+换点、RECOVERING_STUCK ARRIVED 与超时）。"""

    def test_stage2_backoff_suppresses_early_exit_and_enters_strafe(self) -> None:
        rec = UnstuckRecoveryController(
            RecoveryConfig(
                stall_window_sec=0.5,
                min_progress_world=1.0,
                recovery_progress_world=1.0,
                staged_3tier_mode=True,
                tier1_jump_observe_sec=0.4,
                tier2_backoff_sec=0.35,
                tier2_strafe_sec=0.5,
            )
        )
        anchor_pose = PoseEstimate(coord=WorldCoord('r1', 50.0, 50.0), heading_deg=0.0, confidence_level=ConfidenceLevel.HIGH, score=0.95)
        # 触发 Stage 1 并耗尽 0.4s 进入 Stage 2
        t = 0.0
        for _ in range(15):
            out = rec.update(anchor_pose, is_commanding_movement=True, is_pose_trusted=True, dt_sec=0.1, now_ts=t)
            t += 0.1
            if out.tier == UnstuckTier.TIER2_STRAFE:
                break
        self.assertEqual(rec.active_tier, UnstuckTier.TIER2_STRAFE)
        self.assertEqual(out.override_command.reason, 'unstuck_stage2_backoff')

        # 后退阶段角色远离锚点 2.5 单位（> recovery_progress_world=1.0），不得提前退出，必须完整进入侧移
        saw_strafe = False
        backoff_x = 50.0
        for _ in range(6):
            backoff_x -= 0.8  # 持续后退远离原锚点
            backed_pose = PoseEstimate(coord=WorldCoord('r1', backoff_x, 50.0), heading_deg=0.0, confidence_level=ConfidenceLevel.HIGH, score=0.95)
            out = rec.update(backed_pose, is_commanding_movement=True, is_pose_trusted=True, dt_sec=0.1, now_ts=t)
            t += 0.1
            self.assertTrue(out.is_intervening, f'Stage-2 后退阶段不应因后退位移早退: {out}')
            self.assertNotEqual(out.reason, 'unstuck_progress_restored')
            if out.override_command is not None and out.override_command.reason == 'unstuck_stage2_strafe_jump':
                saw_strafe = True
                break
        self.assertTrue(saw_strafe, '完成 Stage-2 后退后必须进入侧移子阶段')

        # 侧移首帧小位移（0.3 < 1.0）也不应因为此前后退累积的锚点距离而误早退
        strafe_pose = PoseEstimate(coord=WorldCoord('r1', backoff_x, 50.3), heading_deg=0.0, confidence_level=ConfidenceLevel.HIGH, score=0.95)
        out_strafe_next = rec.update(strafe_pose, is_commanding_movement=True, is_pose_trusted=True, dt_sec=0.1, now_ts=t)
        self.assertTrue(out_strafe_next.is_intervening)
        self.assertEqual(out_strafe_next.tier, UnstuckTier.TIER2_STRAFE)

    def test_stage3_escalation_sets_cooldown_registers_obstacle_and_reselects(self) -> None:
        region = RegionDescriptor(
            region_id='r1',
            name='r1',
            base_map_path='',
            image_size=(300, 300),
            bounds=WorldBounds(0.0, 0.0, 300.0, 300.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        reg = RegionRegistry()
        reg.register_region(region, set_active=True)
        tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)

        spy = _MockInputSpy()
        guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False)
        kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=spy, pixels_per_deg=6.0, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            rm.upsert_node(ResourceNode('t_stuck', 'stardust', WorldCoord('r1', 90.0, 50.0), est_qty=1, confidence=0.95), now_ts=100.0)
            rm.upsert_node(ResourceNode('t_alt', 'stardust', WorldCoord('r1', 160.0, 140.0), est_qty=1, confidence=0.95), now_ts=100.0)

            planner = DynamicPlanner(
                region_registry=reg,
                terrain_maps={'r1': tmap},
                resource_manager=rm,
                db=db,
            )
            # 验证 DynamicPlanner 公开 resource_manager 属性
            self.assertIs(planner.resource_manager, rm)

            rec = UnstuckRecoveryController(
                RecoveryConfig(
                    stall_window_sec=0.4,
                    min_progress_world=1.0,
                    recovery_progress_world=1.0,
                    staged_3tier_mode=True,
                    tier1_jump_observe_sec=0.4,
                    tier2_backoff_sec=0.2,
                    tier2_strafe_sec=0.4,
                    tier3_target_cooldown_sec=180.0,
                    obstacle_ahead_distance=15.0,
                    obstacle_radius_world=8.0,
                )
            )
            ctrl = RealtimeNavigationController(
                planner=planner,
                follower=PathFollower(),
                recovery=rec,
                executor=exe,
                db=db,
            )
            goal = CollectionGoal(target_counts={'stardust': 2}, allow_teleport=False)
            stuck_pose = PoseEstimate(coord=WorldCoord('r1', 30.0, 50.0), heading_deg=0.0, confidence_level=ConfidenceLevel.HIGH, score=0.95)
            dec = _ok_decision()

            stage3_ts = None
            stage3_res = None
            t = 100.0
            for _ in range(30):
                res = ctrl.step(stuck_pose, dec, goal, dt_sec=0.1, now_ts=t)
                if res.status == 'REPLANNED' and res.recovery_output is not None and res.recovery_output.tier == UnstuckTier.TIER4_BLOCKED_ESCALATE:
                    stage3_ts = t
                    stage3_res = res
                    break
                t += 0.1

            self.assertIsNotNone(stage3_res)
            assert stage3_res is not None and stage3_ts is not None
            # 1. 原卡死目标已正确施加 180s 临时冷却
            stuck_node = rm.get_node('t_stuck')
            assert stuck_node is not None
            self.assertEqual(stuck_node.status, ResourceStatus.UNAVAILABLE)
            self.assertIsNotNone(stuck_node.next_available_at)
            assert stuck_node.next_available_at is not None
            self.assertAlmostEqual(stuck_node.next_available_at, stage3_ts + 180.0, places=3)
            # 2. 即使触发器是 TARGET_UNAVAILABLE，前方动态障碍也已注册至地形图与数据库
            self.assertEqual(len(tmap.list_dynamic_obstacles()), 1)
            self.assertEqual(len(db.list_obstacle_hotspots(region_id='r1')), 1)
            # 3. 已切换至备选目标 t_alt
            self.assertIsNotNone(stage3_res.active_target)
            assert stage3_res.active_target is not None
            self.assertEqual(stage3_res.active_target.node_id, 't_alt')

    def test_recovering_stuck_handles_arrived_and_target_timeout(self) -> None:
        # 状态机必须允许 RECOVERING_STUCK -> APPROACHING_COLLECTIBLE
        self.assertIn(TaskState.APPROACHING_COLLECTIBLE, ALLOWED_TRANSITIONS[TaskState.RECOVERING_STUCK])

        def _make_engine(db: NavDatabase, pose_box: dict, max_target_sec: float = 60.0):
            region = RegionDescriptor(
                region_id='r1',
                name='r1',
                base_map_path='',
                image_size=(200, 200),
                bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
                transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
            )
            reg = RegionRegistry()
            reg.register_region(region, set_active=True)
            tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
            rm = ResourceManager(db)
            rm.upsert_node(ResourceNode('n1', 'stardust', WorldCoord('r1', 60.0, 50.0), est_qty=1, confidence=0.95), now_ts=0.0)
            rm.upsert_node(ResourceNode('n2', 'stardust', WorldCoord('r1', 140.0, 50.0), est_qty=1, confidence=0.95), now_ts=0.0)

            spy = _MockInputSpy()
            guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False)
            kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
            mouse = Win32MouseDriver(send_input_fn=spy, pixels_per_deg=6.0, sleep_fn=lambda _: None)
            exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)
            planner = DynamicPlanner(region_registry=reg, terrain_maps={'r1': tmap}, resource_manager=rm, db=db)
            rec = UnstuckRecoveryController(
                RecoveryConfig(
                    stall_window_sec=0.3,
                    min_progress_world=1.0,
                    staged_3tier_mode=True,
                    tier1_jump_observe_sec=5.0,
                    tier2_backoff_sec=1.0,
                    tier2_strafe_sec=5.0,
                )
            )
            nav = RealtimeNavigationController(
                planner=planner,
                follower=PathFollower(config=FollowerConfig(final_arrival_radius=3.0)),
                recovery=rec,
                executor=exe,
                db=db,
            )
            det = CollectibleDetector()
            col = CollectionInteractor(det, exe, rm, db, config=CollectorConfig(simulated_pickups=True))
            eng = CollectionTaskEngine(
                planner=planner,
                nav_controller=nav,
                collector=col,
                collectible_detector=det,
                resource_manager=rm,
                executor=exe,
                pose_provider=lambda _f, ts: (
                    PoseEstimate(
                        coord=WorldCoord('r1', pose_box['x'], pose_box['y']),
                        heading_deg=0.0,
                        confidence_level=ConfidenceLevel.HIGH,
                        score=0.95,
                        timestamp_monotonic=ts,
                    ),
                    _ok_decision(),
                ),
                db=db,
                config=TaskEngineConfig(
                    target_counts={'stardust': 2},
                    max_target_duration_sec=max_target_sec,
                    enable_en_route_discovery=False,
                ),
            )
            return eng, kb

        blank = np.full((540, 960, 3), 80, dtype=np.uint8)

        # 子场景 A: 脱困期间抵达目标 -> RECOVERING_STUCK -> APPROACHING_COLLECTIBLE（不再永久冻结）
        with NavDatabase(':memory:') as db_a:
            pbox = {'x': 20.0, 'y': 50.0}
            eng, _ = _make_engine(db_a, pbox, max_target_sec=60.0)
            eng.start(CollectionGoal(target_counts={'stardust': 2}, allow_teleport=False), now_ts=0.0)
            t = 0.0
            for _ in range(15):
                t += 0.1
                snap = eng.step(blank, is_foreground=True, dt_sec=0.1, now_ts=t)
                if snap.state == TaskState.RECOVERING_STUCK:
                    break
            self.assertEqual(snap.state, TaskState.RECOVERING_STUCK)
            # 模拟跳跃落地进入目标到达半径
            pbox['x'], pbox['y'] = 59.0, 50.0
            t += 0.1
            snap_arr = eng.step(blank, is_foreground=True, dt_sec=0.1, now_ts=t)
            self.assertEqual(snap_arr.state, TaskState.APPROACHING_COLLECTIBLE)

        # 子场景 B: 脱困期间单点超时 -> 释放按键并转入 REPLANNING 切换下一目标
        with NavDatabase(':memory:') as db_b:
            pbox = {'x': 20.0, 'y': 50.0}
            eng, kb = _make_engine(db_b, pbox, max_target_sec=2.0)
            eng.start(CollectionGoal(target_counts={'stardust': 2}, allow_teleport=False), now_ts=0.0)
            t = 0.0
            entered_recovery = False
            timed_out_to_replan = False
            for _ in range(40):
                t += 0.1
                snap = eng.step(blank, is_foreground=True, dt_sec=0.1, now_ts=t)
                if snap.state == TaskState.RECOVERING_STUCK:
                    entered_recovery = True
                if entered_recovery and snap.state == TaskState.REPLANNING:
                    timed_out_to_replan = True
                    break
            self.assertTrue(entered_recovery)
            self.assertTrue(timed_out_to_replan, 'RECOVERING_STUCK 必须受 max_target_duration_sec 约束超时重规划')
            self.assertEqual(kb.pressed_keys, set())


class P04P05ManifestOriginAndLiveAutoRegionTest(unittest.TestCase):
    """P0-4/P0-5: 统一 manifest origin/world_width/world_height + 非 ASCII 路径 + 实机自动选区剔除占位 wishfield。"""

    def test_app_manifest_origin_scale_unicode_path_and_legacy_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            maps_root = tmp / '中文底图目录'
            rdir = maps_root / 'stoneville'
            rdir.mkdir(parents=True, exist_ok=True)
            img = _make_distinct_map_img(seed=303, w=500, h=400)
            cv2.imencode('.png', img)[1].tofile(str(rdir / '_map-frame.png'))
            (rdir / '_manifest.json').write_text(
                json.dumps(
                    {
                        'region_id': 'stoneville',
                        'width': 500,
                        'height': 400,
                        'world_width': 1000.0,
                        'world_height': 800.0,
                        'origin': [250.0, 200.0],
                        'file': '_map-frame.png',
                    }
                ),
                encoding='utf-8',
            )
            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=maps_root,
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=True,
            )
            with AutonomousCollectorApp(cfg) as app:
                desc = app.region_registry.get_region('stoneville')
                self.assertEqual(desc.image_size, (500, 400))
                self.assertAlmostEqual(desc.bounds.min_x, -500.0)
                self.assertAlmostEqual(desc.bounds.max_x, 500.0)
                self.assertAlmostEqual(desc.bounds.min_y, -400.0)
                self.assertAlmostEqual(desc.bounds.max_y, 400.0)
                w0 = desc.transform.pixel_to_world(250.0, 200.0, region_id='stoneville')
                self.assertAlmostEqual(w0.x, 0.0)
                self.assertAlmostEqual(w0.y, 0.0)

                vp = app._build_vision_pipeline_for_region('stoneville', simulation=True)
                self.assertAlmostEqual(vp.locator.transform.origin_px[0], 250.0)
                self.assertAlmostEqual(vp.locator.transform.origin_px[1], 200.0)
                self.assertAlmostEqual(vp.locator.transform.world_per_px, 2.0)

        # 旧版 wishfield manifest（无 origin 字段）仍回退 (537.0, 373.0)
        cfg_legacy = AppRuntimeConfig(
            db_path=Path(':memory:'),
            map_dir=REPO_ROOT / 'maps' / 'wishfield',
            maps_root=None,
            learned_world_json=None,
            region_id='wishfield',
            telemetry_path=None,
            control_inbox_path=None,
            dry_run=True,
        )
        with AutonomousCollectorApp(cfg_legacy) as app_legacy:
            desc_w = app_legacy.region_registry.get_region('wishfield')
            self.assertAlmostEqual(desc_w.bounds.min_x, -537.0)
            self.assertAlmostEqual(desc_w.bounds.min_y, -373.0)

    def test_live_auto_select_excludes_placeholder_wishfield_and_cli_probe_avoids_wishfield_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            maps_root = tmp / 'maps'
            shutil.copytree(REPO_ROOT / 'maps' / 'wishfield', maps_root / 'wishfield')
            shutil.copytree(REPO_ROOT / 'maps' / 'star_sea', maps_root / 'star_sea')
            stone_dir = maps_root / 'stoneville'
            stone_dir.mkdir(parents=True, exist_ok=True)
            img = _make_distinct_map_img(seed=404, w=512, h=512)
            cv2.imencode('.png', img)[1].tofile(str(stone_dir / '_map-frame.png'))
            (stone_dir / '_manifest.json').write_text(
                json.dumps(
                    {
                        'region_id': 'stoneville',
                        'width': 512,
                        'height': 512,
                        'world_width': 512,
                        'world_height': 512,
                        'origin': [256.0, 256.0],
                        'file': '_map-frame.png',
                    }
                ),
                encoding='utf-8',
            )
            learned = tmp / 'learned.json'
            # 故意在占位 wishfield 放 5 个点、在真实 stoneville 放 2 个点：实机自动选区必须跳过占位 wishfield 并选中 stoneville
            learned.write_text(
                json.dumps(
                    {
                        'schema_version': 'learned_world_v1',
                        'resources': [
                            {'node_id': f'wf_{i}', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': float(i * 10), 'y': 0.0, 'est_qty': 1, 'confidence': 0.9}
                            for i in range(5)
                        ] + [
                            {'node_id': 'sv_1', 'material_type': 'stardust', 'region_id': 'stoneville', 'x': 10.0, 'y': 10.0, 'est_qty': 1, 'confidence': 0.95},
                            {'node_id': 'sv_2', 'material_type': 'stardust', 'region_id': 'stoneville', 'x': 20.0, 'y': 10.0, 'est_qty': 1, 'confidence': 0.95},
                        ],
                    }
                ),
                encoding='utf-8',
            )
            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=maps_root / 'wishfield',
                maps_root=maps_root,
                learned_world_json=learned,
                region_id='wishfield',
                auto_select_region=True,
                preferred_materials=('stardust',),
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=False,
                enable_hotkey_monitor=False,
                assist_mode=True,
            )
            with AutonomousCollectorApp(cfg) as app:
                self.assertEqual(app.active_region_id, 'stoneville')

            # CLI: 未传 --region 的实机 --probe-live 不应在占位 wishfield 预校验崩溃（rc=0，不会报底图重复）
            proc_auto = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / 'start_nav.py'),
                    '--probe-live',
                    '--maps-root',
                    str(maps_root),
                    '--learned-json',
                    str(learned),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc_auto.returncode, 0, f'未传 --region 的实机探测不应崩在 wishfield: stderr={proc_auto.stderr}')
            payload = json.loads(proc_auto.stdout)
            self.assertEqual(payload['schema_version'], 'live_probe_v1')
            self.assertEqual(payload['region_id'], 'stoneville')

            # CLI: 显式传入 --region wishfield 实机仍必须拒绝占位底图（rc=2）
            proc_explicit = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / 'start_nav.py'),
                    '--probe-live',
                    '--region',
                    'wishfield',
                    '--maps-root',
                    str(maps_root),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc_explicit.returncode, 2)


if __name__ == '__main__':
    unittest.main()
