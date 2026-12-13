"""P5-01 单元测试：采集物视觉检测器与采集交互确认闭环（合成帧 + 真实截图夹具 + 全 Mock 输入）。"""
from __future__ import annotations

import ast
import ctypes
from pathlib import Path
from typing import Any, List, Tuple
import unittest

import cv2
import numpy as np

from core.contracts import ResourceNode, ResourceStatus, WorldCoord
from core.input_ctrl import (
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    SCAN_CODES,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.resource import ResourceManager
from core.safety import SafetyGuard, VK_F12
from core.storage import NavDatabase
from core.task import (
    CollectionInteractor,
    CollectionOutcomeStatus,
    CollectorConfig,
)
from core.vision import CollectibleDetector

REPO_ROOT = Path(__file__).resolve().parents[1]
IMAGES_DIR = REPO_ROOT / 'tests' / 'images'
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class _MockKeySpy:
    def __init__(self) -> None:
        self.key_events: List[Tuple[int, bool]] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.key_events.append((int(inp.ki.wScan), bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)))
        return int(n_inputs)

    def key_downs(self, key_name: str) -> int:
        sc = SCAN_CODES[key_name]
        return sum(1 for scan, is_up in self.key_events if scan == sc and not is_up)


def _make_empty_playfield_frame() -> np.ndarray:
    # 柔和灰绿自然背景（960x540），不含任何采集物高光或交互提示框
    return np.full((540, 960, 3), (95, 125, 100), dtype=np.uint8)


def _make_collectible_frame(with_material: bool = True, with_prompt: bool = True) -> np.ndarray:
    frame = _make_empty_playfield_frame()
    if with_material:
        # 紫粉高光星尘（BGR -> HSV H~150, S~200, V~245）
        cv2.circle(frame, (480, 310), 14, (240, 75, 245), -1)
    if with_prompt:
        # 模拟屏幕中右侧深色半透胶囊 + 白色 F 键帽高亮提示框（位于 prompt_roi 540..770, 220..380）
        cv2.rectangle(frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(frame, (622, 287), (678, 298), (242, 242, 242), -1)
    return frame


class P501PurityAstTest(unittest.TestCase):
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


class CollectibleDetectorTest(unittest.TestCase):
    """合成帧与 tests/images/ 真实截图夹具检测验证。"""

    def test_synthetic_collectible_prompt_and_abnormal_screens(self) -> None:
        detector = CollectibleDetector()

        # 正常含目标 + 交互提示帧
        det = detector.detect(_make_collectible_frame(True, True), target_material='stardust')
        self.assertTrue(det.detected)
        self.assertTrue(det.prompt_visible)
        self.assertEqual(det.material_type, 'stardust')
        self.assertIsNotNone(det.center_norm)
        assert det.center_norm is not None
        self.assertAlmostEqual(det.center_norm[0], 480.0, delta=6.0)
        self.assertAlmostEqual(det.center_norm[1], 310.0, delta=6.0)

        # 空白自然背景帧 -> 不误报
        det_empty = detector.detect(_make_empty_playfield_frame(), target_material='stardust')
        self.assertFalse(det_empty.detected)
        self.assertFalse(det_empty.prompt_visible)
        self.assertEqual(det_empty.confidence, 0.0)

        # 纯白过曝与全黑帧 -> 安全返回空结果
        white_frame = np.full((540, 960, 3), 252, dtype=np.uint8)
        black_frame = np.zeros((540, 960, 3), dtype=np.uint8)
        self.assertFalse(detector.detect(white_frame).detected)
        self.assertFalse(detector.detect(black_frame).detected)

    def test_real_screenshot_fixtures_stability_and_map_no_false_prompt(self) -> None:
        detector = CollectibleDetector()
        for fname in ('purple-rocks.png', 'shards.png', 'shore-flowers.png', 'map.png'):
            path = IMAGES_DIR / fname
            self.assertTrue(path.exists(), f'缺少夹具截图: {path}')
            img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertIsNotNone(img)
            det = detector.detect(img)
            self.assertGreaterEqual(det.processing_ms, 0.0)
            if fname == 'map.png':
                self.assertFalse(det.prompt_visible, '大地图界面不应误报 F 键拾取提示')


class CollectionInteractorTest(unittest.TestCase):
    """采集成功回写、空点屏蔽、重试超时与急停安全阻断全路径闭环测试。"""

    def _build_interactor(self, db: NavDatabase, spy: _MockKeySpy, pressed_vks: set[int]):
        mgr = ResourceManager(db)
        detector = CollectibleDetector()
        guard = SafetyGuard(
            emergency_vks=(VK_F12,),
            key_state_fn=lambda vk: 0x8000 if vk in pressed_vks else 0,
        )
        kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=spy, sleep_fn=lambda _: None)
        executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)
        interactor = CollectionInteractor(
            detector=detector,
            executor=executor,
            resource_manager=mgr,
            db=db,
            config=CollectorConfig(
                interact_key='F',
                presence_check_frames=2,
                max_interact_attempts=3,
                interact_cooldown_sec=0.5,
            ),
        )
        return interactor, mgr, guard, kb

    def test_success_and_depleted_dual_paths(self) -> None:
        spy = _MockKeySpy()
        with NavDatabase(':memory:') as db:
            interactor, mgr, _, _ = self._build_interactor(db, spy, set())
            mgr.upsert_node(
                ResourceNode('n_ok', 'stardust', WorldCoord('r1', 10.0, 20.0), est_qty=2, confidence=0.95),
                now_ts=100.0,
            )
            mgr.upsert_node(
                ResourceNode('n_empty', 'stardust', WorldCoord('r1', 30.0, 40.0), est_qty=1, confidence=0.90),
                now_ts=100.0,
            )

            # 1. 成功路径：观测到目标 -> 发送 1 次 F -> 收到独立拾取回执 -> SUCCESS + COLLECTED_COOLDOWN + 流水
            r1 = interactor.step('n_ok', 'stardust', _make_collectible_frame(True, True), expected_yield=2, now_ts=100.0)
            self.assertEqual(r1.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
            self.assertEqual(spy.key_downs('F'), 1)

            r2 = interactor.step('n_ok', 'stardust', _make_empty_playfield_frame(), expected_yield=2, pickup_feedback_detected=True, now_ts=100.2)
            self.assertEqual(r2.status, CollectionOutcomeStatus.SUCCESS)
            self.assertEqual(r2.actual_yield, 2)
            node_after = mgr.get_node('n_ok')
            self.assertIsNotNone(node_after)
            assert node_after is not None
            self.assertEqual(node_after.status, ResourceStatus.COLLECTED_COOLDOWN)
            logs = db.list_collection_logs('n_ok')
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0]['success'], 1)
            self.assertEqual(logs[0]['actual_yield'], 2)

            # 2. 空点失效路径：连续 2 帧无目标无提示 -> UNAVAILABLE_DEPLETED，0 次无效 F 按键
            spy.key_events.clear()
            e1 = interactor.step('n_empty', 'stardust', _make_empty_playfield_frame(), now_ts=110.0)
            self.assertEqual(e1.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
            e2 = interactor.step('n_empty', 'stardust', _make_empty_playfield_frame(), now_ts=110.2)
            self.assertEqual(e2.status, CollectionOutcomeStatus.UNAVAILABLE_DEPLETED)
            self.assertEqual(spy.key_downs('F'), 0)
            self.assertEqual(mgr.get_node('n_empty').status, ResourceStatus.UNAVAILABLE)

    def test_interact_timeout_and_safety_halt(self) -> None:
        spy = _MockKeySpy()
        pressed_vks: set[int] = set()
        with NavDatabase(':memory:') as db:
            interactor, mgr, guard, _ = self._build_interactor(db, spy, pressed_vks)
            mgr.upsert_node(
                ResourceNode('n_stuck', 'stardust', WorldCoord('r1', 50.0, 50.0), est_qty=1, confidence=0.90),
                now_ts=200.0,
            )
            frame_vis = _make_collectible_frame(True, True)

            # 连续 3 次交互后目标仍未消失 -> 第 4 步（过冷却后）返回 INTERACTION_TIMEOUT 并标记 UNAVAILABLE
            t = 200.0
            final_res = None
            for _ in range(5):
                final_res = interactor.step('n_stuck', 'stardust', frame_vis, now_ts=t)
                if final_res.status == CollectionOutcomeStatus.INTERACTION_TIMEOUT:
                    break
                t += 0.6
            assert final_res is not None
            self.assertEqual(final_res.status, CollectionOutcomeStatus.INTERACTION_TIMEOUT)
            self.assertEqual(spy.key_downs('F'), 3)
            self.assertEqual(mgr.get_node('n_stuck').status, ResourceStatus.UNAVAILABLE)

            # 失焦阻断测试：0 次新按键
            spy.key_events.clear()
            r_unfocused = interactor.step('n_stuck', 'stardust', frame_vis, is_foreground=False, now_ts=210.0)
            self.assertEqual(r_unfocused.status, CollectionOutcomeStatus.HALTED_BY_SAFETY)
            self.assertEqual(spy.key_events, [])

            # F12 急停阻断测试：0 次新按键
            pressed_vks.add(VK_F12)
            guard.poll_once()
            r_estop = interactor.step('n_stuck', 'stardust', frame_vis, is_foreground=True, now_ts=211.0)
            self.assertEqual(r_estop.status, CollectionOutcomeStatus.HALTED_BY_SAFETY)
            self.assertEqual(spy.key_events, [])


if __name__ == '__main__':
    unittest.main()
