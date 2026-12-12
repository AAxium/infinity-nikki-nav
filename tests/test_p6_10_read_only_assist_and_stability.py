"""P6-10 单元测试：3 项实机稳定性修复（防误检/REPLANNING 失锁恢复/1Hz 心跳）与纯只读视觉领航模式（--assist-mode）。"""
from __future__ import annotations

import ast
import ctypes
from pathlib import Path
import sys
from typing import Any, List, Tuple
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import snapshot_to_dict  # noqa: E402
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
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.mapping import (  # noqa: E402
    CoordinateTransform,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WaypointGraph,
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
)
from core.planner import CollectionGoal, DynamicPlanner, ReplanConfig, ReplanTrigger  # noqa: E402
from core.resource import ResourceManager  # noqa: E402
from core.safety import SafetyGuard, VK_F12  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.task import (  # noqa: E402
    CollectionInteractor,
    CollectionTaskEngine,
    CollectorConfig,
    TaskEngineConfig,
    TaskState,
)
from core.task.engine import compute_assist_guidance  # noqa: E402
from core.vision import CollectibleDetector  # noqa: E402
from start_nav import format_heartbeat_line  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class _AnyInputSpy:
    """记录一切键盘与鼠标 SendInput 事件，用于断言 --assist-mode 严格零输入。"""

    def __init__(self) -> None:
        self.events: List[int] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type in (INPUT_KEYBOARD, INPUT_MOUSE):
            self.events.append(int(inp.type))
        return int(n_inputs)


def _make_pose(region_id: str, x: float, y: float, heading_deg: float, ts: float) -> Tuple[PoseEstimate, LocalizationDecision]:
    pose = PoseEstimate(
        coord=WorldCoord(region_id=region_id, x=x, y=y),
        heading_deg=heading_deg,
        confidence_level=ConfidenceLevel.HIGH,
        score=0.92,
        source='test_sim',
        timestamp_monotonic=ts,
    )
    dec = LocalizationDecision(
        confidence_level=ConfidenceLevel.HIGH,
        confidence_score=0.92,
        recovery_state=RecoveryState.NORMAL_TRACKING,
        should_halt_movement=False,
        is_pose_trusted=True,
        recommended_action='CONTINUE',
        reason='locked',
    )
    return pose, dec


def _make_lost_pose(ts: float) -> Tuple[PoseEstimate, LocalizationDecision]:
    pose = PoseEstimate(
        coord=None,
        heading_deg=None,
        confidence_level=ConfidenceLevel.LOST,
        score=0.0,
        source='test_lost',
        timestamp_monotonic=ts,
    )
    dec = LocalizationDecision(
        confidence_level=ConfidenceLevel.LOST,
        confidence_score=0.0,
        recovery_state=RecoveryState.CRITICAL_LOST,
        should_halt_movement=True,
        is_pose_trusted=False,
        recommended_action='HALT',
        reason='lost',
    )
    return pose, dec


def _build_engine_harness(
    db: NavDatabase,
    *,
    assist_mode: bool = False,
    pose_provider=None,
    discovery_cooldown_sec: float = 3.0,
    discovery_min_confidence: float = 0.82,
    max_lost_frames: int = 30,
    max_lost_sec: float = 5.0,
):
    reg = RegionDescriptor(
        region_id='stoneville',
        name='stoneville',
        base_map_path='',
        image_size=(400, 400),
        bounds=WorldBounds(0.0, 0.0, 400.0, 400.0),
        transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
    )
    registry = RegionRegistry()
    registry.register_region(reg, set_active=True)
    tmap = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
    rm = ResourceManager(db)
    rm.upsert_node(
        ResourceNode(
            node_id='stoneville:starlight_pursuit:n1',
            material_type='starlight_pursuit',
            coord=WorldCoord(region_id='stoneville', x=130.0, y=100.0),
        ),
        now_ts=1.0,
    )
    rm.upsert_node(
        ResourceNode(
            node_id='stoneville:starlight_pursuit:n2',
            material_type='starlight_pursuit',
            coord=WorldCoord(region_id='stoneville', x=130.0, y=60.0),
        ),
        now_ts=1.0,
    )

    spy = _AnyInputSpy()
    guard = SafetyGuard(emergency_vks=(VK_F12,), key_state_fn=lambda _: 0, watch_signal_file=False)
    kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
    ms = Win32MouseDriver(send_input_fn=spy, sleep_fn=lambda _: None)
    exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms)

    planner = DynamicPlanner(
        region_registry=registry,
        terrain_maps={'stoneville': tmap},
        waypoint_graph=WaypointGraph(),
        resource_manager=rm,
        db=db,
        replan_config=ReplanConfig(),
    )
    nav = RealtimeNavigationController(
        planner=planner,
        follower=PathFollower(config=FollowerConfig(), pid_config=PIDConfig()),
        recovery=UnstuckRecoveryController(RecoveryConfig()),
        executor=exe,
        db=db,
        config=NavControllerConfig(),
    )
    det = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
    collector = CollectionInteractor(
        detector=det,
        executor=exe,
        resource_manager=rm,
        db=db,
        config=CollectorConfig(contact_materials=('starlight_pursuit',), contact_confirm_distance_world=3.5),
    )
    engine = CollectionTaskEngine(
        planner=planner,
        nav_controller=nav,
        collector=collector,
        collectible_detector=det,
        resource_manager=rm,
        executor=exe,
        pose_provider=pose_provider,
        db=db,
        config=TaskEngineConfig(
            enable_en_route_discovery=(not assist_mode),
            discovery_cooldown_sec=discovery_cooldown_sec,
            discovery_min_confidence=discovery_min_confidence,
            max_lost_frames=max_lost_frames,
            max_lost_sec=max_lost_sec,
            assist_mode=assist_mode,
        ),
    )
    return engine, rm, spy, det


class P610PurityAstTest(unittest.TestCase):
    """AST 零禁用依赖门禁。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py')))
        targets.append(REPO_ROOT / 'start_nav.py')
        violations = []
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
        self.assertEqual(violations, [], f'存在禁用导入: {violations}')


class ReplanLostRecoveryAndFalseDiscoveryTest(unittest.TestCase):
    """验证 REPLANNING 单帧失锁自动转恢复不退出，以及暖色背景干扰不引发误发现刷屏。"""

    def test_replanning_brief_pose_none_recovers_without_abort(self) -> None:
        pose_state = {'lost': False}

        def _provider(_frame: np.ndarray, ts: float):
            if pose_state['lost']:
                return _make_lost_pose(ts)
            return _make_pose('stoneville', 100.0, 100.0, 0.0, ts)

        blank = np.full((540, 960, 3), (70, 95, 75), dtype=np.uint8)
        with NavDatabase(':memory:') as db:
            engine, _, _, _ = _build_engine_harness(db, assist_mode=False, pose_provider=_provider)
            engine.start(CollectionGoal(target_counts={'starlight_pursuit': 2}), now_ts=0.0)
            for i in range(5):
                snap = engine.step(blank, is_foreground=True, dt_sec=0.1, now_ts=0.1 * (i + 1))
            self.assertEqual(snap.state, TaskState.NAVIGATING)

            # 强制进入 REPLANNING，并让接下来 3 帧 pose=None（短时失锁）
            engine._pending_trigger = ReplanTrigger.OFF_ROUTE
            engine._fsm.transition_to(TaskState.REPLANNING, 'test_replan', 1.0)
            pose_state['lost'] = True
            for i in range(3):
                snap = engine.step(blank, is_foreground=True, dt_sec=0.1, now_ts=1.1 + 0.1 * i)
                self.assertEqual(snap.state, TaskState.RECOVERING_LOCALIZATION)
                self.assertNotEqual(snap.exit_reason, 'missing_pose_for_replan')

            # 恢复定位 -> 自动回到 REPLANNING -> 重新进入 NAVIGATING
            pose_state['lost'] = False
            snap = engine.step(blank, is_foreground=True, dt_sec=0.1, now_ts=1.5)
            self.assertEqual(snap.state, TaskState.REPLANNING)
            snap = engine.step(blank, is_foreground=True, dt_sec=0.1, now_ts=1.6)
            self.assertEqual(snap.state, TaskState.NAVIGATING)

    def test_warm_ambient_background_does_not_spam_false_discoveries(self) -> None:
        # 构造含大片暖黄草地/柔和日光斑（高饱和或低亮度）的干扰画面，不应触发 starlight_pursuit 误发现
        noisy = np.full((540, 960, 3), (65, 145, 195), dtype=np.uint8)  # 暖黄褐草地
        cv2.rectangle(noisy, (200, 120), (760, 420), (80, 185, 225), -1)  # 大面积暖色阳光斑
        with NavDatabase(':memory:') as db:
            engine, _, _, det = _build_engine_harness(
                db,
                assist_mode=False,
                pose_provider=lambda _f, ts: _make_pose('stoneville', 100.0, 100.0, 0.0, ts),
            )
            res = det.detect(noisy, target_material='starlight_pursuit')
            self.assertFalse(res.detected, '大面积暖色草地/阳光背景不应误判为 starlight_pursuit')

            engine.start(CollectionGoal(target_counts={'starlight_pursuit': 2}), now_ts=0.0)
            for i in range(15):
                snap = engine.step(noisy, is_foreground=True, dt_sec=0.1, now_ts=0.1 * (i + 1))
            self.assertEqual(snap.discovered_nodes_count, 0)
            self.assertEqual(snap.replan_count, 0)


class AssistModeAndHeartbeatTest(unittest.TestCase):
    """纯只读领航模式：零键鼠注入、相对方位/距离指引、手动靠近自动触碰销点切下一点、1Hz 心跳格式化。"""

    def test_assist_mode_zero_inputs_guidance_auto_confirm_and_heartbeat(self) -> None:
        cur = {'x': 100.0, 'y': 100.0, 'hdg': 0.0}

        def _provider(_frame: np.ndarray, ts: float):
            return _make_pose('stoneville', cur['x'], cur['y'], cur['hdg'], ts)

        blank = np.full((540, 960, 3), (70, 95, 75), dtype=np.uint8)
        with NavDatabase(':memory:') as db:
            engine, rm, spy, _ = _build_engine_harness(db, assist_mode=True, pose_provider=_provider)
            engine.start(CollectionGoal(target_counts={'starlight_pursuit': 2}), now_ts=0.0)

            # 推进至 NAVIGATING，目标应锁定较近的 n1 (130, 100)（正东 0°，距离 30.0）
            for i in range(5):
                snap = engine.step(blank, is_foreground=True, dt_sec=0.1, now_ts=0.1 * (i + 1))
            self.assertEqual(snap.state, TaskState.NAVIGATING)
            self.assertTrue(snap.assist_mode)
            self.assertEqual(snap.active_target_id, 'stoneville:starlight_pursuit:n1')
            self.assertAlmostEqual(snap.target_distance, 30.0, delta=0.5)
            self.assertEqual(snap.turn_hint, '直行')

            # 角色朝向偏向南方 (-45°)，目标仍在正东 (0°) -> 需左转 45°
            cur['hdg'] = -45.0
            snap_left = engine.step(blank, is_foreground=True, dt_sec=0.1, now_ts=1.0)
            self.assertIn('左前方', snap_left.turn_hint)
            self.assertGreater(snap_left.turn_deg, 30.0)

            # 校验遥测字典与 1 Hz 心跳行格式
            payload = snapshot_to_dict(
                snap_left,
                dry_run=False,
                is_stopped=False,
                stop_reason=None,
                window_found=True,
                seed_stats={},
            )
            self.assertTrue(payload['assist_mode'])
            self.assertEqual(payload['turn_hint'], snap_left.turn_hint)
            self.assertIsNotNone(payload['target_distance'])

            hb = format_heartbeat_line(snap_left, now_str='22:55:00')
            self.assertIn('[22:55:00]', hb)
            self.assertIn('[领航]', hb)
            self.assertIn('stoneville', hb)
            self.assertIn('左前方', hb)
            self.assertIn('0/2', hb)

            # 玩家走近时先观察光球，随后吸收，不能仅凭距离销点。
            cur['x'], cur['y'], cur['hdg'] = 129.0, 100.0, 0.0
            orb = blank.copy()
            orb[288:312, 468:492] = (220, 240, 255)
            for i in range(7):
                snap = engine.step(orb if i < 3 else blank, is_foreground=True, dt_sec=0.1, now_ts=2.0 + 0.1 * i)
            self.assertEqual(snap.collections_succeeded, 1)
            self.assertEqual(rm.get_node('stoneville:starlight_pursuit:n1').status, ResourceStatus.COLLECTED_COOLDOWN)
            self.assertEqual(snap.active_target_id, 'stoneville:starlight_pursuit:n2')
            # n2 在正北 (130, 60)，当前朝向正东 (0°) -> 指引应为向左转 90° 左右
            self.assertIn('左', snap.turn_hint)
            # 全程严格零键鼠输入
            self.assertEqual(len(spy.events), 0, f'--assist-mode 严禁调用任何 SendInput: {spy.events}')


if __name__ == '__main__':
    unittest.main()
