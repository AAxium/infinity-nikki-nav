"""P1-01 单元测试：core/ 零耦合纯度、独立安全急停总线、Win32 窗口定位与零 GDI 泄漏 BitBlt 捕获。

覆盖：
  1. AST 纯度检查：core/ 下全部 .py 文件对 ok / pynput / PySide6 / shiboken6 导入数严格为 0；
     core/contracts.py 对 Win32 API 导入数为 0。
  2. SafetyGuard：Mock GetAsyncKeyState 验证 F12/End 物理急停（同步与后台守护线程）、
     失焦阻断、外部 trigger_estop、共享信号文件与受控 reset。
  3. GameWindowLocator：Mock Win32 验证进程名/窗口类/标题匹配、客户区屏幕坐标裁剪与前台检测。
  4. Win32BitBltCapture：验证 BGR 通道提取与 960x540 归一化、全黑帧拦截、最小化窗口拦截，
     以及连续 1000 帧与异常路径下 GDI 句柄创建与释放严格配对（零泄漏）。
"""
from __future__ import annotations

import ast
import ctypes
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.contracts import (  # noqa: E402
    NORM_HEIGHT,
    NORM_WIDTH,
    ConfidenceLevel,
    ControlCommand,
    FramePacket,
    PlannedPath,
    PoseEstimate,
    RegionMap,
    ResourceNode,
    ResourceStatus,
    TargetCandidate,
    TaskState,
    WorldCoord,
)
from core.input_ctrl.capture import CaptureError, Win32BitBltCapture, Win32GdiApi  # noqa: E402
from core.input_ctrl.window import GameWindowLocator, WindowInfo  # noqa: E402
from core.safety import SafetyGuard, VK_END, VK_F12  # noqa: E402


class CorePurityAstTest(unittest.TestCase):
    """AST 静态纯度守卫：确保 core/ 零 ok-script / pynput / PySide6 依赖。"""

    FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}

    def test_core_has_zero_forbidden_imports(self):
        core_dir = ROOT / 'core'
        py_files = sorted(core_dir.rglob('*.py'))
        self.assertGreaterEqual(len(py_files), 5)
        violations = []
        for path in py_files:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        if top in self.FORBIDDEN_ROOTS:
                            violations.append((str(path.relative_to(ROOT)), node.lineno, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split('.')[0]
                    if top in self.FORBIDDEN_ROOTS:
                        violations.append((str(path.relative_to(ROOT)), node.lineno, node.module))
        self.assertEqual([], violations, f'发现禁止依赖: {violations}')

    def test_contracts_has_no_win32_dependencies(self):
        contracts_path = ROOT / 'core' / 'contracts.py'
        tree = ast.parse(contracts_path.read_text(encoding='utf-8'))
        forbidden = {'ctypes', 'win32gui', 'win32process', 'win32con', 'win32ui', 'psutil'}
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.extend(a.name.split('.')[0] for a in node.names if a.name.split('.')[0] in forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split('.')[0] in forbidden:
                    found.append(node.module)
        self.assertEqual([], found)

    def test_contract_types_instantiable(self):
        coord = WorldCoord(region_id='star_sea', x=12.5, y=-44.0)
        pose = PoseEstimate(coord=coord, heading_deg=90.0, confidence_level=ConfidenceLevel.HIGH, score=0.92)
        node = ResourceNode(node_id='n1', material_type='stardust', coord=coord, est_qty=3, status=ResourceStatus.AVAILABLE)
        cand = TargetCandidate(
            node_id='n1', coord=coord, material_type='stardust',
            expected_yield=3, est_travel_s=8.0, est_collect_s=2.0, terrain_risk=0.1, score=0.3,
        )
        path = PlannedPath(plan_id='p1', target_node_id='n1', waypoints=(coord,), total_cost=10.0)
        cmd = ControlCommand(move_vec=(0.0, 1.0), yaw_delta_deg=2.5, max_duration_s=0.2)
        rmap = RegionMap(region_id='star_sea', name='星海', image_path='data/maps/star_sea.png', width=960, height=495)
        self.assertEqual(ConfidenceLevel.HIGH, pose.confidence_level)
        self.assertEqual(TaskState.NAVIGATING.value, 'NAVIGATING')
        self.assertEqual('n1', node.node_id)
        self.assertEqual('n1', cand.node_id)
        self.assertEqual('p1', path.plan_id)
        self.assertAlmostEqual(0.2, cmd.max_duration_s)
        self.assertEqual('star_sea', rmap.region_id)


class SafetyGuardTest(unittest.TestCase):
    """独立安全守卫：F12/End 物理急停、失焦阻断、后台守护线程与受控重置。"""

    def test_f12_and_end_trigger_estop_and_reset(self):
        pressed = {VK_F12: 0, VK_END: 0}
        callbacks = []
        guard = SafetyGuard(
            key_state_fn=lambda vk: pressed.get(vk, 0),
            on_estop=lambda r: callbacks.append(r),
        )
        self.assertTrue(guard.is_action_allowed(is_foreground=True))
        self.assertFalse(guard.is_action_allowed(is_foreground=False))

        # 触发 F12
        pressed[VK_F12] = 0x8000
        self.assertFalse(guard.is_action_allowed(is_foreground=True))
        self.assertTrue(guard.is_stopped)
        self.assertTrue(guard.estop_event.is_set())
        self.assertEqual('hotkey_VK_F12', guard.stop_reason)
        self.assertEqual(['hotkey_VK_F12'], callbacks)

        # 受控重置后恢复允许，再测试 VK_END
        pressed[VK_F12] = 0
        guard.reset()
        self.assertFalse(guard.is_stopped)
        self.assertIsNone(guard.stop_reason)
        self.assertTrue(guard.is_action_allowed(is_foreground=True))

        pressed[VK_END] = 0x8000
        self.assertTrue(guard.poll_once())
        self.assertEqual('hotkey_VK_END', guard.stop_reason)
        self.assertFalse(guard.is_action_allowed(is_foreground=True))

    def test_background_daemon_monitor_detects_hotkey(self):
        state = {'f12': 0}
        guard = SafetyGuard(
            poll_interval_s=0.01,
            key_state_fn=lambda vk: state['f12'] if vk == VK_F12 else 0,
        )
        with guard:
            self.assertTrue(guard.status_dict()['monitoring'])
            state['f12'] = 0x8000
            self.assertTrue(guard.estop_event.wait(timeout=0.5))
            self.assertEqual('hotkey_VK_F12', guard.stop_reason)

    def test_external_estop_and_signal_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            sig = Path(tmp) / 'emergency_stop.json'
            guard = SafetyGuard(
                key_state_fn=lambda _vk: 0,
                signal_file=sig,
                watch_signal_file=True,
            )
            self.assertTrue(guard.is_action_allowed(True))
            sig.write_text(json.dumps({'active': True, 'reason': 'console_estop'}), encoding='utf-8')
            self.assertFalse(guard.is_action_allowed(True))
            self.assertEqual('console_estop', guard.stop_reason)

            # 首次原因不可被后续外部触发覆盖
            self.assertFalse(guard.trigger_estop('second_reason'))
            self.assertEqual('console_estop', guard.stop_reason)


class GameWindowLocatorTest(unittest.TestCase):
    """Mock Win32 API 验证窗口匹配与客户区坐标换算。"""

    def test_locate_excludes_titlebar_and_detects_foreground(self):
        fake_hwnd = 123456

        def fake_enum(cb, extra):
            cb(999999, extra)    # 无关窗口
            cb(fake_hwnd, extra)  # 目标游戏窗口

        with (
            mock.patch("core.input_ctrl.window.win32gui"),
            mock.patch("core.input_ctrl.window.win32process"),
            mock.patch('core.input_ctrl.window.win32gui.EnumWindows', side_effect=fake_enum),
            mock.patch('core.input_ctrl.window.win32gui.IsWindowVisible', side_effect=lambda h: True),
            mock.patch('core.input_ctrl.window.win32gui.IsIconic', side_effect=lambda h: False),
            mock.patch('core.input_ctrl.window.win32gui.GetClassName', side_effect=lambda h: 'UnrealWindow' if h == fake_hwnd else 'Notepad'),
            mock.patch('core.input_ctrl.window.win32gui.GetWindowText', side_effect=lambda h: '无限暖暖  ' if h == fake_hwnd else '记事本'),
            mock.patch('core.input_ctrl.window.win32gui.GetForegroundWindow', return_value=fake_hwnd),
            mock.patch('core.input_ctrl.window.win32gui.GetClientRect', return_value=(0, 0, 1920, 1080)),
            mock.patch('core.input_ctrl.window.win32gui.ClientToScreen', return_value=(100, 60)),
            mock.patch('core.input_ctrl.window.win32process.GetWindowThreadProcessId', return_value=(1, 4321)),
            mock.patch('core.input_ctrl.window.psutil.Process') as mock_proc,
        ):
            mock_proc.return_value.name.return_value = 'X6Game-Win64-Shipping.exe'
            locator = GameWindowLocator(ensure_dpi_aware=False)
            info = locator.locate()
            self.assertEqual(fake_hwnd, info.hwnd)
            self.assertEqual(4321, info.pid)
            self.assertEqual((100, 60, 2020, 1140), info.client_rect)
            self.assertEqual((1920, 1080), (info.width, info.height))
            self.assertTrue(info.is_foreground)


class _CountingFakeGdi:
    """可统计全部 GDI 句柄创建与释放次数的桩实现，并向缓冲区填充测试 BGRA 像素。"""

    def __init__(self, pixel_bgr=(40, 120, 200), fail_bitblt=False, add_noise=True):
        self.pixel_bgr = pixel_bgr
        self.fail_bitblt = fail_bitblt
        self.add_noise = add_noise
        self.counts = {
            'get_window_dc': 0,
            'release_dc': 0,
            'create_compatible_dc': 0,
            'delete_dc': 0,
            'create_compatible_bitmap': 0,
            'delete_object': 0,
            'select_object': 0,
            'bit_blt': 0,
            'get_di_bits': 0,
        }
        self._next_handle = 100

    def _alloc(self):
        self._next_handle += 1
        return self._next_handle

    def build_api(self) -> Win32GdiApi:
        def get_window_dc(_hwnd):
            self.counts['get_window_dc'] += 1
            return self._alloc()

        def create_compatible_dc(_src_dc):
            self.counts['create_compatible_dc'] += 1
            return self._alloc()

        def create_compatible_bitmap(_src_dc, _w, _h):
            self.counts['create_compatible_bitmap'] += 1
            return self._alloc()

        def select_object(_mem_dc, _obj):
            self.counts['select_object'] += 1
            return 777  # old object handle

        def bit_blt(_mem_dc, _x, _y, _w, _h, _src_dc, _sx, _sy, _rop):
            self.counts['bit_blt'] += 1
            return 0 if self.fail_bitblt else 1

        def get_di_bits(_mem_dc, _bmp, _start, lines, buf_ptr, _bmi_ptr, _usage):
            self.counts['get_di_bits'] += 1
            # 通过 ctypes 将测试 BGRA 数据写入调用方 numpy 缓冲区
            w = _bmi_ptr._obj.bmiHeader.biWidth
            h = abs(_bmi_ptr._obj.bmiHeader.biHeight)
            arr = np.ctypeslib.as_array(
                ctypes.cast(buf_ptr, ctypes.POINTER(ctypes.c_uint8)),
                shape=(h, w, 4),
            )
            arr[:, :, 0] = self.pixel_bgr[0]
            arr[:, :, 1] = self.pixel_bgr[1]
            arr[:, :, 2] = self.pixel_bgr[2]
            arr[:, :, 3] = 255
            if self.add_noise and h > 2 and w > 2:
                arr[0:h // 2, 0:w // 2, 0] = min(255, self.pixel_bgr[0] + 25)
            return lines

        def delete_object(_obj):
            self.counts['delete_object'] += 1
            return 1

        def delete_dc(_dc):
            self.counts['delete_dc'] += 1
            return 1

        def release_dc(_hwnd, _dc):
            self.counts['release_dc'] += 1
            return 1

        return Win32GdiApi(
            get_window_dc=get_window_dc,
            create_compatible_dc=create_compatible_dc,
            create_compatible_bitmap=create_compatible_bitmap,
            select_object=select_object,
            bit_blt=bit_blt,
            get_di_bits=get_di_bits,
            delete_object=delete_object,
            delete_dc=delete_dc,
            release_dc=release_dc,
        )


class _StubLocator:
    def __init__(self, info: WindowInfo):
        self.info = info

    def locate(self, require_visible=True, allow_minimized=False) -> WindowInfo:
        return self.info


class Win32BitBltCaptureTest(unittest.TestCase):
    """BitBlt 捕获契约、全黑帧拒绝与 1000 帧 GDI 句柄配对零泄漏测试。"""

    def _make_info(self, width=320, height=180, minimized=False, foreground=True) -> WindowInfo:
        return WindowInfo(
            hwnd=5555,
            pid=9999,
            exe_name='X6Game-Win64-Shipping.exe',
            title='无限暖暖',
            class_name='UnrealWindow',
            client_rect=(10, 20, 10 + width, 20 + height),
            width=width,
            height=height,
            is_visible=not minimized,
            is_minimized=minimized,
            is_foreground=foreground,
        )

    def test_capture_outputs_bgr_and_960x540_norm_frame(self):
        fake_gdi = _CountingFakeGdi(pixel_bgr=(30, 110, 210))
        cap = Win32BitBltCapture(
            locator=_StubLocator(self._make_info(width=1280, height=720)),
            gdi=fake_gdi.build_api(),
        )
        pkt = cap.capture()
        self.assertIsInstance(pkt, FramePacket)
        self.assertEqual(1, pkt.frame_id)
        self.assertEqual((720, 1280, 3), pkt.raw_bgr.shape)
        self.assertEqual((NORM_HEIGHT, NORM_WIDTH, 3), pkt.norm_bgr.shape)
        self.assertEqual((1280, 720), pkt.raw_size)
        self.assertEqual((10, 20, 1290, 740), pkt.client_rect)
        self.assertTrue(pkt.is_foreground)
        self.assertEqual(210, int(pkt.raw_bgr[-1, -1, 2]))  # R 通道准确位于 index 2 (BGR)

    def test_black_frame_is_rejected(self):
        fake_gdi = _CountingFakeGdi(pixel_bgr=(0, 0, 0), add_noise=False)
        cap = Win32BitBltCapture(
            locator=_StubLocator(self._make_info(width=160, height=90)),
            gdi=fake_gdi.build_api(),
        )
        with self.assertRaises(CaptureError) as ctx:
            cap.capture()
        self.assertEqual('black_frame', ctx.exception.reason)
        # 即使拒绝全黑帧，GDI 句柄仍必须 100% 配对释放
        self.assertEqual(fake_gdi.counts['get_window_dc'], fake_gdi.counts['release_dc'])
        self.assertEqual(fake_gdi.counts['create_compatible_dc'], fake_gdi.counts['delete_dc'])
        self.assertEqual(fake_gdi.counts['create_compatible_bitmap'], fake_gdi.counts['delete_object'])

    def test_minimized_window_is_rejected_without_allocating_gdi(self):
        fake_gdi = _CountingFakeGdi()
        cap = Win32BitBltCapture(
            locator=_StubLocator(self._make_info(width=0, height=0, minimized=True)),
            gdi=fake_gdi.build_api(),
        )
        with self.assertRaises(CaptureError) as ctx:
            cap.capture()
        self.assertEqual('window_minimized', ctx.exception.reason)
        self.assertEqual(0, fake_gdi.counts['get_window_dc'])

    def test_1000_frames_strict_gdi_pairing_and_error_cleanup(self):
        # 1) 连续抓取 1000 帧：创建与释放计数必须严格相等
        fake_gdi = _CountingFakeGdi(pixel_bgr=(50, 90, 140))
        cap = Win32BitBltCapture(
            locator=_StubLocator(self._make_info(width=160, height=90)),
            gdi=fake_gdi.build_api(),
        )
        for i in range(1000):
            pkt = cap.capture()
            self.assertEqual(i + 1, pkt.frame_id)
        self.assertEqual(1000, fake_gdi.counts['get_window_dc'])
        self.assertEqual(1000, fake_gdi.counts['release_dc'])
        self.assertEqual(1000, fake_gdi.counts['create_compatible_dc'])
        self.assertEqual(1000, fake_gdi.counts['delete_dc'])
        self.assertEqual(1000, fake_gdi.counts['create_compatible_bitmap'])
        self.assertEqual(1000, fake_gdi.counts['delete_object'])
        self.assertEqual(2000, fake_gdi.counts['select_object'])  # 选入 + 恢复原对象

        # 2) BitBlt 失败路径同样必须 100% 释放 GDI 句柄
        fail_gdi = _CountingFakeGdi(fail_bitblt=True)
        fail_cap = Win32BitBltCapture(
            locator=_StubLocator(self._make_info(width=160, height=90)),
            gdi=fail_gdi.build_api(),
        )
        with self.assertRaises(CaptureError) as ctx:
            fail_cap.capture()
        self.assertEqual('bitblt_failed', ctx.exception.reason)
        self.assertEqual(1, fail_gdi.counts['release_dc'])
        self.assertEqual(1, fail_gdi.counts['delete_dc'])
        self.assertEqual(1, fail_gdi.counts['delete_object'])
        self.assertEqual(2, fail_gdi.counts['select_object'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
