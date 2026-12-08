"""P6-07 单元测试：鼠标左键平滑拖拽抓图+MAD自检、失锁重同步节流加速、多区域自动加载干跑闭环。"""
from __future__ import annotations

import ast
import ctypes
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from typing import Any, List, Tuple
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import AppRuntimeConfig, AutonomousCollectorApp  # noqa: E402
from core.contracts import (  # noqa: E402
    ConfidenceLevel,
    FramePacket,
    LocalizationDecision,
    PoseEstimate,
    RecoveryState,
)
from core.input_ctrl import (  # noqa: E402
    CaptureBackend,
    INPUT,
    INPUT_MOUSE,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowInfo,
)
from core.input_ctrl.keyboard import (  # noqa: E402
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
)
from core.mapping import CoordinateTransform, RegionDescriptor, TerrainMap, TerrainType, WorldBounds  # noqa: E402
from core.resource import ResourceManager  # noqa: E402
from core.safety import SafetyGuard, VK_F12  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.vision import CollectibleDetector, OpenWorldVideoLearner, VideoLearningConfig  # noqa: E402
from tools.capture_region_map import capture_region_map_grid  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_map_frame(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((540, 960, 3), (155, 130, 95), dtype=np.uint8)
    for _ in range(90):
        cx = int(rng.integers(140, 860))
        cy = int(rng.integers(60, 480))
        rx = int(rng.integers(18, 65))
        ry = int(rng.integers(14, 48))
        col = (int(rng.integers(80, 170)), int(rng.integers(120, 195)), int(rng.integers(95, 185)))
        cv2.ellipse(img, (cx, cy), (rx, ry), 0, 0, 360, col, -1)
        cv2.ellipse(img, (cx, cy), (rx, ry), 0, 0, 360, (70, 90, 75), 2)
    cv2.rectangle(img, (44, 514), (168, 524), (90, 185, 240), -1)
    cv2.rectangle(img, (24, 18), (88, 32), (245, 245, 245), -1)
    return img


class _MouseSpy:
    def __init__(self) -> None:
        self.flags: List[int] = []
        self.coords: List[Tuple[int, int]] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_MOUSE:
            self.flags.append(int(inp.mi.dwFlags))
            self.coords.append((int(inp.mi.dx), int(inp.mi.dy)))
        return int(n_inputs)


class _SeqCapturer(CaptureBackend):
    def __init__(self, frames: List[np.ndarray]) -> None:
        self._frames = frames
        self._idx = 0

    def capture(self) -> FramePacket:
        frame = self._frames[min(self._idx, len(self._frames) - 1)]
        self._idx += 1
        h, w = frame.shape[:2]
        return FramePacket(
            frame_id=self._idx,
            timestamp_monotonic=float(self._idx),
            raw_bgr=frame,
            norm_bgr=frame,
            raw_size=(w, h),
            client_rect=(0, 0, w, h),
            is_foreground=True,
        )


class _DynamicWindowLocator:
    def __init__(self, foreground_seq: List[bool]) -> None:
        self._seq = foreground_seq
        self._idx = 0

    def locate(self, require_visible: bool = True, allow_minimized: bool = False) -> WindowInfo:
        fg = self._seq[min(self._idx, len(self._seq) - 1)]
        self._idx += 1
        return WindowInfo(
            hwnd=12345,
            pid=999,
            exe_name='X6Game-Win64-Shipping.exe',
            title='无限暖暖',
            class_name='UnrealWindow',
            client_rect=(0, 0, 960, 540),
            width=960,
            height=540,
            is_visible=True,
            is_minimized=False,
            is_foreground=fg,
        )


class _AlwaysLostPipeline:
    """恒定返回 LOST 的伪造视觉定位管线，用于精确计数跨区重同步调用次数。"""

    def __init__(self) -> None:
        self.calls: int = 0

    def process_frame(self, pkt: FramePacket) -> Any:
        self.calls += 1
        pose = PoseEstimate(
            coord=None,
            heading_deg=None,
            confidence_level=ConfidenceLevel.LOST,
            score=0.0,
            source='mock_lost',
            timestamp_monotonic=pkt.timestamp_monotonic,
        )
        dec = LocalizationDecision(
            confidence_level=ConfidenceLevel.LOST,
            confidence_score=0.0,
            recovery_state=RecoveryState.CRITICAL_LOST,
            should_halt_movement=True,
            is_pose_trusted=False,
            recommended_action='HALT',
            reason='mock_lost',
        )
        return SimpleNamespace(frame_id=pkt.frame_id, pose=pose, decision=dec)


class P607PurityAstTest(unittest.TestCase):
    """AST 零禁用依赖门禁。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py')))
        targets.extend([
            REPO_ROOT / 'start_nav.py',
            REPO_ROOT / 'tools' / 'capture_region_map.py',
            REPO_ROOT / 'tools' / 'learn_from_video.py',
        ])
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


class MouseDragCaptureTest(unittest.TestCase):
    """鼠标左键平滑拖拽抓图、MAD 有效位移自检与中途急停/失焦零粘滞测试。"""

    def test_drag_sequence_mad_check_and_mid_drag_unfocus_release(self) -> None:
        frames_diff = [_make_map_frame(10 + i) for i in range(4)]
        frames_same = [_make_map_frame(99)] * 4

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)

            # 1. 差异帧 -> 验证左键按下 -> 多步移动 -> 松开，且 pan_effective=True
            spy = _MouseSpy()
            guard = SafetyGuard(emergency_vks=(VK_F12,), key_state_fn=lambda _: 0, watch_signal_file=False)
            kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
            ms = Win32MouseDriver(send_input_fn=spy, sleep_fn=lambda _: None)
            exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms)

            res_ok = capture_region_map_grid(
                'miraland',
                tmp / 'diff',
                grid=(2, 2),
                drag_ratio=0.38,
                drag_steps=6,
                drag_step_delay_sec=0.0,
                locator=_DynamicWindowLocator([True]),
                capturer=_SeqCapturer(frames_diff),
                executor=exe,
                safety_guard=guard,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res_ok['status'], 'ok')
            self.assertEqual(res_ok['captured_count'], 4)
            self.assertTrue(res_ok['pan_effective'])
            self.assertIsNone(res_ok['pan_warning'])
            downs = sum(1 for f in spy.flags if f & MOUSEEVENTF_LEFTDOWN)
            ups = sum(1 for f in spy.flags if f & MOUSEEVENTF_LEFTUP)
            moves = sum(1 for f in spy.flags if f & MOUSEEVENTF_MOVE)
            self.assertEqual(downs, 3)  # 2x2 共 3 次拖拽
            self.assertEqual(ups, 3)    # 每次按下必配对松开
            self.assertGreaterEqual(moves, 18)

            # 2. 重复帧 -> pan_effective=False 且给出明确告警
            res_same = capture_region_map_grid(
                'firework_isles',
                tmp / 'same',
                grid=(2, 2),
                drag_steps=4,
                drag_step_delay_sec=0.0,
                locator=_DynamicWindowLocator([True]),
                capturer=_SeqCapturer(frames_same),
                executor=exe,
                safety_guard=guard,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res_same['status'], 'ok')
            self.assertFalse(res_same['pan_effective'])
            self.assertIsNotNone(res_same['pan_warning'])

            # 3. 拖拽中途失焦 -> 立即中止且左键按下/松开严格配对（零粘滞）
            spy_abort = _MouseSpy()
            ms_abort = Win32MouseDriver(send_input_fn=spy_abort, sleep_fn=lambda _: None)
            exe_abort = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms_abort)
            # 前 3 次 locate 前台（初始校验 + drag 前校验 + 开始前检查），第 4 次（拖拽第 1 步）失焦
            loc_unfocus = _DynamicWindowLocator([True, True, True, False, False])
            res_abort = capture_region_map_grid(
                'miraland',
                tmp / 'abort',
                grid=(2, 2),
                drag_steps=8,
                drag_step_delay_sec=0.0,
                locator=loc_unfocus,
                capturer=_SeqCapturer(frames_diff),
                executor=exe_abort,
                safety_guard=guard,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(res_abort['status'], 'aborted_unfocused')
            downs_a = sum(1 for f in spy_abort.flags if f & MOUSEEVENTF_LEFTDOWN)
            ups_a = sum(1 for f in spy_abort.flags if f & MOUSEEVENTF_LEFTUP)
            self.assertEqual(downs_a, ups_a, '拖拽中途失焦必须立即松开左键，零粘滞')


class LostResyncThrottlingTest(unittest.TestCase):
    """连续 20 帧 LOST 场景下跨区全图重同步节流与进度回调测试。"""

    def test_consecutive_lost_throttles_cross_region_resync(self) -> None:
        reg_a = RegionDescriptor(
            region_id='miraland',
            name='miraland',
            base_map_path='',
            image_size=(200, 200),
            bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        tmap_a = TerrainMap.create_passable_default(reg_a, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
        vp_a = _AlwaysLostPipeline()
        vp_b = _AlwaysLostPipeline()
        vp_c = _AlwaysLostPipeline()

        progress_events = []
        blank = np.zeros((540, 960, 3), dtype=np.uint8)
        frames = [(float(i) * 0.5, blank) for i in range(20)]

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            learner = OpenWorldVideoLearner(
                resource_manager=rm,
                terrain_map=tmap_a,
                detector=CollectibleDetector(),
                region_pipelines={'miraland': vp_a, 'firework_isles': vp_b, 'star_sea': vp_c},
                region_terrains={'miraland': tmap_a},
                config=VideoLearningConfig(
                    region_id='miraland',
                    lost_resync_interval=5,
                    coarse_resync_enabled=False,
                ),
            )
            rep = learner.learn_from_frames(
                frames,
                expected_sampled_frames=20,
                progress_callback=progress_events.append,
            )

        self.assertEqual(rep.sampled_frames, 20)
        self.assertEqual(rep.localized_frames, 0)
        # 20 帧连续 LOST，间隔 5 帧重同步：仅在第 1、6、11、16 帧执行 4 次跨区全扫（而非 20 次）
        self.assertEqual(learner.resync_probe_count, 4)
        self.assertEqual(vp_a.calls, 4)
        self.assertEqual(vp_b.calls, 4)
        self.assertEqual(vp_c.calls, 4)
        self.assertGreaterEqual(len(progress_events), 5)


class MultiRegionRuntimeDryRunTest(unittest.TestCase):
    """AutonomousCollectorApp 多区域自动扫描注册与跨区 learned_world.json 干跑锁定目标测试。"""

    def test_auto_registers_multiple_regions_and_locks_star_sea_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            maps_root = tmp / 'maps'
            for rid in ('wishfield', 'star_sea', 'miraland'):
                rdir = maps_root / rid
                rdir.mkdir(parents=True, exist_ok=True)
                img = np.full((300, 400, 3), 120, dtype=np.uint8)
                cv2.imencode('.png', img)[1].tofile(str(rdir / '_map-frame.png'))
                manifest = {
                    'region_id': rid,
                    'width': 400,
                    'height': 300,
                    'world_width': 400,
                    'world_height': 300,
                    'origin': [200.0, 150.0],
                    'file': '_map-frame.png',
                }
                (rdir / '_manifest.json').write_text(json.dumps(manifest), encoding='utf-8')

            learned_path = tmp / 'learned_world.json'
            learned_payload = {
                'schema_version': 'learned_world_v1',
                'region_id': 'miraland',
                'learned_road_cells': 6,
                'resources': [
                    {
                        'node_id': 'star_sea:starlight_pursuit:n1',
                        'material_type': 'starlight_pursuit',
                        'region_id': 'star_sea',
                        'x': -300.0,
                        'y': -200.0,
                        'est_qty': 1,
                        'confidence': 0.95,
                        'source': 'video_open_world_contact_pickup',
                    },
                    {
                        'node_id': 'star_sea:starlight_pursuit:n2',
                        'material_type': 'starlight_pursuit',
                        'region_id': 'star_sea',
                        'x': -280.0,
                        'y': -200.0,
                        'est_qty': 1,
                        'confidence': 0.95,
                        'source': 'video_open_world_contact_pickup',
                    },
                ],
            }
            learned_path.write_text(json.dumps(learned_payload), encoding='utf-8')

            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=maps_root / 'wishfield',
                maps_root=maps_root,
                learned_world_json=learned_path,
                region_id='wishfield',
                auto_select_region=True,
                preferred_materials=('starlight_pursuit',),
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=True,
            )
            with AutonomousCollectorApp(cfg) as app:
                registered = {r.region_id for r in app.region_registry.list_regions()}
                self.assertTrue({'wishfield', 'star_sea', 'miraland'}.issubset(registered))
                self.assertEqual(app.active_region_id, 'star_sea')

                app.start_collection({'starlight_pursuit': 2}, now_ts=0.0)
                snap = app.tick(dt_sec=0.1)
                for _ in range(4):
                    snap = app.tick(dt_sec=0.1)
                self.assertNotEqual(snap.exit_reason, 'NO_REACHABLE_TARGETS')
                self.assertIsNotNone(snap.active_target_id)
                self.assertTrue(str(snap.active_target_id).startswith('star_sea:starlight_pursuit:'))


if __name__ == '__main__':
    unittest.main()
