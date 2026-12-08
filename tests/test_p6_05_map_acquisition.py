"""P6-05 单元测试：视频大地图帧离线提取与实机受控大地图抓图安全门控（全 Mock 零物理键鼠）。"""
from __future__ import annotations

import ast
import ctypes
from pathlib import Path
import sys
import tempfile
from typing import Any, List, Tuple
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import FramePacket  # noqa: E402
from core.input_ctrl import (  # noqa: E402
    CaptureBackend,
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowInfo,
    WindowNotFoundError,
)
from core.safety import SafetyGuard, VK_F12  # noqa: E402
from tools.capture_region_map import capture_region_map_grid, parse_grid_spec  # noqa: E402
from tools.extract_map_from_video import (  # noqa: E402
    extract_map_frames_from_videos,
    is_full_map_screen,
)

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_synthetic_full_map_frame(seed: int) -> np.ndarray:
    """生成无小地图圆环、含丰富地图纹理与左下角金色缩放滑条的 960×540 模拟大地图画面。"""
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
    # 模拟左下角大地图金色缩放滑条 (- [===] +)
    cv2.rectangle(img, (44, 514), (168, 524), (90, 185, 240), -1)
    # 模拟左上角「地图」亮白标题条
    cv2.rectangle(img, (24, 18), (88, 32), (245, 245, 245), -1)
    return img


def _make_synthetic_open_world_frame() -> np.ndarray:
    """生成带左上角清晰圆形小地图外环（(90, 82), r=51）且无大地图缩放条的模拟大世界画面。"""
    rng = np.random.default_rng(999)
    img = np.full((540, 960, 3), (155, 130, 95), dtype=np.uint8)
    for _ in range(90):
        cx = int(rng.integers(140, 860))
        cy = int(rng.integers(60, 480))
        rx = int(rng.integers(18, 65))
        ry = int(rng.integers(14, 48))
        col = (int(rng.integers(80, 170)), int(rng.integers(120, 195)), int(rng.integers(95, 185)))
        cv2.ellipse(img, (cx, cy), (rx, ry), 0, 0, 360, col, -1)
        cv2.ellipse(img, (cx, cy), (rx, ry), 0, 0, 360, (70, 90, 75), 2)
    cv2.circle(img, (90, 82), 51, (120, 160, 130), -1)
    cv2.circle(img, (90, 82), 51, (245, 245, 245), 3)
    return img


class _MockKeySpy:
    def __init__(self) -> None:
        self.events: List[Tuple[int, bool]] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.events.append((int(inp.ki.wScan), bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)))
        return int(n_inputs)


class _FakeWindowLocator:
    def __init__(self, win: WindowInfo | None) -> None:
        self.win = win

    def locate(self, require_visible: bool = True, allow_minimized: bool = False) -> WindowInfo:
        if self.win is None:
            raise WindowNotFoundError('no game window')
        return self.win


class _FakeCapturer(CaptureBackend):
    def __init__(self, frame_bgr: np.ndarray, is_foreground: bool = True) -> None:
        self._frame = frame_bgr
        self._fg = is_foreground
        self._seq = 0

    def capture(self) -> FramePacket:
        self._seq += 1
        h, w = self._frame.shape[:2]
        return FramePacket(
            frame_id=self._seq,
            timestamp_monotonic=float(self._seq),
            raw_bgr=self._frame,
            norm_bgr=self._frame,
            raw_size=(w, h),
            client_rect=(0, 0, w, h),
            is_foreground=self._fg,
        )


class P605PurityAstTest(unittest.TestCase):
    """AST 零依赖门禁：确保 core/ 与 P6 新增全部工具零禁用依赖。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py')))
        targets.extend([
            REPO_ROOT / 'start_nav.py',
            REPO_ROOT / 'tools' / 'extract_map_from_video.py',
            REPO_ROOT / 'tools' / 'capture_region_map.py',
            REPO_ROOT / 'tools' / 'build_region_map.py',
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


class VideoMapExtractionTest(unittest.TestCase):
    """合成视频大地图帧自动识别、过渡帧与大世界过滤及去重测试。"""

    def test_extracts_unique_map_frames_and_rejects_open_world_and_black_frames(self) -> None:
        map_a = _make_synthetic_full_map_frame(101)
        map_b = _make_synthetic_full_map_frame(202)
        world_f = _make_synthetic_open_world_frame()
        black_f = np.zeros((540, 960, 3), dtype=np.uint8)

        ok_a, _ = is_full_map_screen(map_a)
        ok_w, _ = is_full_map_screen(world_f)
        ok_blk, _ = is_full_map_screen(black_f)
        self.assertTrue(ok_a)
        self.assertFalse(ok_w)
        self.assertFalse(ok_blk)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vpath = tmp / 'miraland_sample.mp4'
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            writer = cv2.VideoWriter(str(vpath), fourcc, 5.0, (960, 540))
            self.assertTrue(writer.isOpened())
            try:
                for f in (world_f, black_f, map_a, map_a, world_f, map_b, black_f):
                    writer.write(f)
            finally:
                writer.release()

            res = extract_map_frames_from_videos(
                [vpath],
                raw_maps_root=tmp / 'raw',
                diag_dir=tmp / 'diag',
                sample_fps=5.0,
            )
            # map_a 重复出现应去重为 1 张 + map_b 1 张 = 共 2 张
            self.assertEqual(res['extracted_counts']['miraland'], 2)
            self.assertEqual(len(list((tmp / 'diag').glob('*.png'))), 2)

        # 若仓库自带真实截图样例存在，同步校验真图判定精度（map.png=True, world.png=False）
        real_map = REPO_ROOT / 'tests' / 'images' / 'map.png'
        real_world = REPO_ROOT / 'tests' / 'images' / 'world.png'
        if real_map.is_file():
            m_img = cv2.imdecode(np.fromfile(str(real_map), dtype=np.uint8), cv2.IMREAD_COLOR)
            ok_rm, m_rm = is_full_map_screen(m_img)
            self.assertTrue(ok_rm, f'真实大地图样例应判为 True: {m_rm}')
        if real_world.is_file():
            w_img = cv2.imdecode(np.fromfile(str(real_world), dtype=np.uint8), cv2.IMREAD_COLOR)
            ok_rw, m_rw = is_full_map_screen(w_img)
            self.assertFalse(ok_rw, f'真实大世界样例应判为 False: {m_rw}')


class ControlledMapCaptureSafetyTest(unittest.TestCase):
    """tools/capture_region_map.py 全 Mock 安全急停、失焦与非大地图阻断测试。"""

    def _make_win(self, foreground: bool = True) -> WindowInfo:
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
            is_foreground=foreground,
        )

    def test_safety_blocks_and_controlled_2x2_grid_capture(self) -> None:
        self.assertEqual(parse_grid_spec('2x2'), (2, 2))
        map_frame = _make_synthetic_full_map_frame(303)
        world_frame = _make_synthetic_open_world_frame()

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / 'cap'

            # 1. 无游戏窗口 -> 安全退出，0 物理输入
            spy = _MockKeySpy()
            guard = SafetyGuard(emergency_vks=(VK_F12,), key_state_fn=lambda _: 0, watch_signal_file=False)
            kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
            ms = Win32MouseDriver(send_input_fn=spy, sleep_fn=lambda _: None)
            exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms)

            r_nowin = capture_region_map_grid(
                'miraland', out_dir, locator=_FakeWindowLocator(None), capturer=_FakeCapturer(map_frame),
                executor=exe, safety_guard=guard, sleep_fn=lambda _: None,
            )
            self.assertEqual(r_nowin['status'], 'no_game_window')
            self.assertEqual(r_nowin['captured_count'], 0)
            self.assertEqual(len(spy.events), 0)

            # 2. 窗口失焦 -> 安全退出，0 物理输入
            r_unfocus = capture_region_map_grid(
                'miraland', out_dir, locator=_FakeWindowLocator(self._make_win(False)),
                capturer=_FakeCapturer(map_frame, is_foreground=False),
                executor=exe, safety_guard=guard, sleep_fn=lambda _: None,
            )
            self.assertEqual(r_unfocus['status'], 'window_not_foreground')
            self.assertEqual(len(spy.events), 0)

            # 3. 未在大地图界面 -> 安全退出，0 物理输入
            r_notmap = capture_region_map_grid(
                'miraland', out_dir, locator=_FakeWindowLocator(self._make_win(True)),
                capturer=_FakeCapturer(world_frame, is_foreground=True),
                executor=exe, safety_guard=guard, sleep_fn=lambda _: None,
            )
            self.assertEqual(r_notmap['status'], 'not_in_map_screen')
            self.assertEqual(len(spy.events), 0)

            # 4. F12 急停激活 -> 立即阻断，0 物理输入
            guard_estop = SafetyGuard(
                emergency_vks=(VK_F12,),
                key_state_fn=lambda vk: 0x8000 if vk == VK_F12 else 0,
                watch_signal_file=False,
            )
            exe_estop = SafeInputExecutor(safety_guard=guard_estop, keyboard=kb, mouse=ms)
            r_estop = capture_region_map_grid(
                'miraland', out_dir, locator=_FakeWindowLocator(self._make_win(True)),
                capturer=_FakeCapturer(map_frame, is_foreground=True),
                executor=exe_estop, safety_guard=guard_estop, sleep_fn=lambda _: None,
            )
            self.assertEqual(r_estop['status'], 'aborted_estop')
            self.assertTrue(r_estop['safety_stopped'])
            self.assertEqual(len(spy.events), 0)

            # 5. 正常前台大地图 2x2 网格抓图 -> 捕获 4 张图，零粘滞按键
            r_ok = capture_region_map_grid(
                'miraland', out_dir, grid=(2, 2),
                locator=_FakeWindowLocator(self._make_win(True)),
                capturer=_FakeCapturer(map_frame, is_foreground=True),
                executor=exe, safety_guard=guard, sleep_fn=lambda _: None,
            )
            self.assertEqual(r_ok['status'], 'ok')
            self.assertEqual(r_ok['captured_count'], 4)
            self.assertEqual(kb.tracker.pressed_keys, set())


if __name__ == '__main__':
    unittest.main()
