"""P6-10 多通道输入后端（scancode/dev_compat/hwnd_msg/xinput/serial_hid）、探针工具与稳定性回归测试。"""
from __future__ import annotations

import ast
import ctypes
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from core.app import AppRuntimeConfig, AutonomousCollectorApp
from core.contracts import (
    ControlCommand,
    ResourceNode,
    WorldCoord,
)
from core.input_ctrl import (
    HwndMessageKeyboardDriver,
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
    SUPPORTED_INPUT_BACKENDS,
    SafeInputExecutor,
    SerialHIDKeyboardDriver,
    SerialHIDMouseDriver,
    SerialHIDTransport,
    VIRTUAL_KEY_CODES,
    WM_KEYDOWN,
    WM_KEYUP,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowNotFoundError,
    XInputGamepadDriver,
    build_dev_compat_key_input,
    build_hwnd_key_lparam,
)
from core.safety import SafetyGuard, VK_END, VK_F12
from core.task import TaskState
from start_nav import build_arg_parser, format_heartbeat_line
from tools.probe_input_channels import compute_frame_mad, probe_input_channels

REPO_ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_IMPORTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _collect_top_level_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split('.')[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split('.')[0])
    return found


class _MockGamepad:
    """模拟 vgamepad.VX360Gamepad 接口用于离线单测。"""

    def __init__(self) -> None:
        self.left_stick: tuple[float, float] = (0.0, 0.0)
        self.right_stick: tuple[float, float] = (0.0, 0.0)
        self.pressed: list[int] = []
        self.released: list[int] = []
        self.updates: int = 0
        self.resets: int = 0

    def left_joystick_float(self, x_value_float: float = 0.0, y_value_float: float = 0.0) -> None:
        self.left_stick = (float(x_value_float), float(y_value_float))

    def right_joystick_float(self, x_value_float: float = 0.0, y_value_float: float = 0.0) -> None:
        self.right_stick = (float(x_value_float), float(y_value_float))

    def press_button(self, button: int) -> None:
        self.pressed.append(int(button))

    def release_button(self, button: int) -> None:
        self.released.append(int(button))

    def reset(self) -> None:
        self.left_stick = (0.0, 0.0)
        self.right_stick = (0.0, 0.0)
        self.resets += 1

    def update(self) -> None:
        self.updates += 1


class TestP610InputBypassAndStability(unittest.TestCase):
    """P6-10 多通道输入后端、探针工具、急停全释放与 AST 零依赖门禁测试。"""

    def test_ast_zero_forbidden_dependencies(self) -> None:
        targets = list((REPO_ROOT / 'core').rglob('*.py')) + [
            REPO_ROOT / 'start_nav.py',
            REPO_ROOT / 'tools' / 'probe_input_channels.py',
        ]
        violations: list[str] = []
        for path in targets:
            hits = _collect_top_level_imports(path) & FORBIDDEN_IMPORTS
            if hits:
                violations.append(f'{path.relative_to(REPO_ROOT)}: {sorted(hits)}')
        self.assertEqual(violations, [], f'发现禁用依赖导入: {violations}')

    def test_64bit_input_struct_and_dev_compat_vs_scancode(self) -> None:
        # 64 位 Windows 下 ctypes.sizeof(INPUT) 必须为 40 字节
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(INPUT), 40)

        # dev_compat 同时填充 wVk 与 wScan，不置 KEYEVENTF_SCANCODE
        inp_down = build_dev_compat_key_input('W', key_up=False)
        self.assertEqual(inp_down.type, INPUT_KEYBOARD)
        self.assertEqual(inp_down.ki.wVk, VIRTUAL_KEY_CODES['W'])
        self.assertGreater(inp_down.ki.wScan, 0)
        self.assertEqual(inp_down.ki.dwFlags & KEYEVENTF_SCANCODE, 0)
        self.assertEqual(inp_down.ki.dwFlags & KEYEVENTF_KEYUP, 0)

        inp_up = build_dev_compat_key_input('W', key_up=True)
        self.assertTrue(bool(inp_up.ki.dwFlags & KEYEVENTF_KEYUP))

        # 对比 scancode 与 dev_compat 驱动实际发出的 INPUT 结构体
        captured: list[tuple[int, int, int]] = []

        def fake_send(n: int, p_inputs, cb_size: int) -> int:
            inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
            captured.append((int(inp.ki.wVk), int(inp.ki.wScan), int(inp.ki.dwFlags)))
            return int(n)

        kb_dev = Win32KeyboardDriver(send_input_fn=fake_send, register_atexit=False, mode='dev_compat')
        kb_dev.key_down('W')
        kb_dev.release_all()
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0][0], VIRTUAL_KEY_CODES['W'])
        self.assertGreater(captured[0][1], 0)
        self.assertTrue(bool(captured[1][2] & KEYEVENTF_KEYUP))

        captured.clear()
        kb_scan = Win32KeyboardDriver(send_input_fn=fake_send, register_atexit=False, mode='scancode')
        kb_scan.key_down('W')
        kb_scan.release_all()
        self.assertEqual(captured[0][0], 0)
        self.assertTrue(bool(captured[0][2] & KEYEVENTF_SCANCODE))
        self.assertTrue(bool(captured[1][2] & KEYEVENTF_KEYUP))

    def test_hwnd_msg_driver_and_estop_release(self) -> None:
        posted: list[tuple[int, int, int, int]] = []

        def fake_post(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            posted.append((hwnd, msg, wparam, lparam))
            return 1

        guard = SafetyGuard(emergency_vks=(VK_F12, VK_END), key_state_fn=lambda _: 0, watch_signal_file=False)
        kb = HwndMessageKeyboardDriver(hwnd=12345, post_message_fn=fake_post, register_atexit=False)
        mouse = Win32MouseDriver(send_input_fn=lambda n, _p, _c: n, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)

        ok, reason = exe.execute_command(ControlCommand(move_vec=(0.0, 1.0)), is_foreground=True)
        self.assertTrue(ok)
        self.assertEqual(reason, 'executed')
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][0], 12345)
        self.assertEqual(posted[0][1], WM_KEYDOWN)
        self.assertEqual(posted[0][2], VIRTUAL_KEY_CODES['W'])
        self.assertEqual(posted[0][3], build_hwnd_key_lparam('W', key_up=False))

        # 触发 F12 急停，后续输入应被门控阻断并自动 release_all 发出 WM_KEYUP
        guard.trigger_estop('hotkey:F12')
        ok2, reason2 = exe.execute_command(ControlCommand(move_vec=(1.0, 0.0)), is_foreground=True)
        self.assertFalse(ok2)
        self.assertIn('estop', reason2)
        self.assertEqual(posted[-1][1], WM_KEYUP)
        self.assertEqual(kb.pressed_keys, set())

    def test_xinput_driver_mock_and_graceful_unavailability(self) -> None:
        mock_pad = _MockGamepad()
        drv = XInputGamepadDriver(gamepad_obj=mock_pad, register_atexit=False)
        self.assertTrue(drv.is_available)

        drv.key_down('W')
        self.assertEqual(mock_pad.left_stick, (0.0, 1.0))
        drv.key_down('D')
        self.assertEqual(mock_pad.left_stick, (1.0, 1.0))

        drv.turn_yaw_deg(25.0)
        self.assertGreater(mock_pad.right_stick[0], 0.0)
        self.assertGreaterEqual(mock_pad.updates, 3)

        drv.release_all()
        self.assertEqual(mock_pad.left_stick, (0.0, 0.0))
        self.assertEqual(mock_pad.right_stick, (0.0, 0.0))
        self.assertEqual(drv.pressed_keys, set())

        # 未安装 vgamepad 时（无 pad）应优雅标记不可用而非崩溃
        unavail = XInputGamepadDriver(gamepad_obj=None, register_atexit=False)
        if not unavail.is_available:
            self.assertTrue(bool(unavail.unavailable_reason))
            unavail.release_all()  # 无副作用不抛异常

    def test_serial_hid_protocol_and_estop_release(self) -> None:
        frames: list[bytes] = []
        transport = SerialHIDTransport(port='COM9', write_fn=frames.append)
        kb = SerialHIDKeyboardDriver(transport=transport, register_atexit=False, sleep_fn=lambda _: None)
        mouse = SerialHIDMouseDriver(transport=transport, pixels_per_deg=6.0, sleep_fn=lambda _: None)
        guard = SafetyGuard(emergency_vks=(VK_F12, VK_END), key_state_fn=lambda _: 0, watch_signal_file=False)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)

        ok, _ = exe.execute_command(ControlCommand(move_vec=(0.0, 1.0)), is_foreground=True)
        self.assertTrue(ok)
        mouse.move_relative(12, -4)
        kb.release_all()

        decoded = [b.decode('ascii') for b in frames]
        self.assertIn('KD:W\n', decoded)
        self.assertIn('MM:12,-4\n', decoded)
        self.assertIn('RA\n', decoded)

        guard.trigger_estop('hotkey:F12')
        ok2, reason2 = exe.execute_command(ControlCommand(interact_key='F'), is_foreground=True)
        self.assertFalse(ok2)
        self.assertIn('estop', reason2)
        transport.close()

    def test_probe_input_channels_no_window_and_effective_detection(self) -> None:
        # 1. 无游戏窗口时直接退出，零输入
        class _NoWindowLocator:
            def locate(self):
                raise WindowNotFoundError('not found')

        res_no_win = probe_input_channels(
            locator=_NoWindowLocator(),
            capturer=SimpleNamespace(capture=lambda: None, close=lambda: None),
            safety_guard=SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False),
            sleep_fn=lambda _: None,
        )
        self.assertEqual(res_no_win['status'], 'no_game_window')
        self.assertEqual(res_no_win['inputs_sent'], 0)

        # 2. 模拟 dev_compat 生效（画面像素变化 MAD > 2.0）、scancode 无效（静止帧）
        @dataclass
        class _FakeWin:
            hwnd: int = 1001
            title: str = '无限暖暖'
            is_foreground: bool = True
            is_minimized: bool = False

        class _FakeLocator:
            def locate(self):
                return _FakeWin()

        base_frame = np.full((180, 320, 3), 60, dtype=np.uint8)
        moved_frame = np.full((180, 320, 3), 120, dtype=np.uint8)
        # 通道顺序：scancode (无变化: base -> base), dev_compat (有变化: base -> moved)
        frame_seq = [base_frame, base_frame, base_frame, moved_frame]
        idx = {'i': 0}

        class _FakeCapturer:
            def capture(self):
                img = frame_seq[min(idx['i'], len(frame_seq) - 1)]
                idx['i'] += 1
                return SimpleNamespace(norm_bgr=img, is_foreground=True)

            def close(self):
                pass

        noop_send = lambda n, _p, _c: n  # noqa: E731

        def mock_factory(ch: str, _hwnd: int):
            if ch in ('scancode', 'dev_compat'):
                return (
                    Win32KeyboardDriver(send_input_fn=noop_send, register_atexit=False, mode=ch),
                    Win32MouseDriver(send_input_fn=noop_send, sleep_fn=lambda _: None),
                    None,
                )
            return None, None, 'unavailable'

        res = probe_input_channels(
            channels=('scancode', 'dev_compat', 'xinput'),
            hold_sec=0.05,
            yaw_dx=10,
            mad_threshold=2.0,
            focus_game=False,
            locator=_FakeLocator(),
            capturer=_FakeCapturer(),
            safety_guard=SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False),
            driver_factory=mock_factory,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['recommended_backend'], 'dev_compat')
        by_ch = {item['channel']: item for item in res['channels']}
        self.assertFalse(by_ch['scancode']['effective'])
        self.assertTrue(by_ch['dev_compat']['effective'])
        self.assertGreater(by_ch['dev_compat']['frame_mad'], 50.0)
        self.assertEqual(by_ch['xinput']['status'], 'unavailable')

        # 3. F12 急停立即中止探测
        stopped_guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False)
        stopped_guard.trigger_estop('hotkey:F12')
        res_stop = probe_input_channels(
            channels=('dev_compat', 'scancode'),
            focus_game=False,
            locator=_FakeLocator(),
            capturer=_FakeCapturer(),
            safety_guard=stopped_guard,
            driver_factory=mock_factory,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(res_stop['status'], 'aborted_by_safety_guard')
        self.assertEqual(res_stop['inputs_sent'], 0)

    def test_cli_arg_parser_and_app_backend_wiring(self) -> None:
        parser = build_arg_parser()
        args = parser.parse_args(
            ['--dry-run', '--goal', 'starlight_pursuit=2', '--input-backend', 'dev_compat', '--serial-port', 'COM5']
        )
        self.assertEqual(args.input_backend, 'dev_compat')
        self.assertEqual(args.serial_port, 'COM5')
        for b in ('scancode', 'dev_compat', 'hwnd_msg', 'xinput', 'serial_hid'):
            self.assertIn(b, SUPPORTED_INPUT_BACKENDS)

        # 验证 AppRuntimeConfig 在 assist_mode 与 dry_run 下零输入启动且心跳格式正确
        cfg = AppRuntimeConfig(
            db_path=Path(':memory:'),
            map_dir=REPO_ROOT / 'maps' / 'wishfield',
            maps_root=None,
            learned_world_json=None,
            telemetry_path=None,
            control_inbox_path=None,
            dry_run=True,
            assist_mode=True,
            input_backend='dev_compat',
        )
        with AutonomousCollectorApp(cfg) as app:
            app.resource_manager.upsert_node(
                ResourceNode(
                    node_id='wishfield:starlight_pursuit:t1',
                    material_type='starlight_pursuit',
                    coord=WorldCoord('wishfield', 120.0, 80.0),
                    est_qty=1,
                    confidence=0.95,
                ),
                now_ts=0.0,
            )
            app.start_collection({'starlight_pursuit': 1}, now_ts=0.0)
            snap = app.tick(dt_sec=0.1)
            hb = format_heartbeat_line(snap, now_str='12:00:00')
            self.assertIn('[12:00:00]', hb)
            self.assertIn('[领航]', hb)
            self.assertNotEqual(snap.state, TaskState.ABORTED_SAFE)


if __name__ == '__main__':
    unittest.main()
