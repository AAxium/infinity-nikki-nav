"""Batch 2 P1 回归测试：实机时钟/epoch分离、SafetyGuard急停全链路、UIPI与多后端输入、钥匙模式回执预检（全 Mock 零物理输入）。"""
from __future__ import annotations

import ast
import ctypes
import gc
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, List, Tuple
import unittest
from unittest.mock import Mock, patch
import weakref

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import AppRuntimeConfig, AutonomousCollectorApp  # noqa: E402
from core.contracts import ControlCommand  # noqa: E402
from core.input_ctrl import (  # noqa: E402
    HwndMessageKeyboardDriver,
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    SafeInputExecutor,
    SerialHIDKeyboardDriver,
    SerialHIDTransport,
    WM_KEYDOWN,
    WM_KEYUP,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowNotFoundError,
    XInputGamepadDriver,
)
from core.input_ctrl.keyboard import (  # noqa: E402
    ERROR_ACCESS_DENIED,
    UIPIAccessDeniedError,
    XINPUT_BUTTON_MAP,
)
from core.safety import SafetyGuard, VK_F12  # noqa: E402
import make_shortcut  # noqa: E402
import start_flow  # noqa: E402
import start_nav  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}
FORBIDDEN_MSG_APIS = {
    'PostMessage', 'PostMessageW', 'PostMessageA',
    'SendMessage', 'SendMessageW', 'SendMessageA',
}


class _MockGamepad:
    def __init__(self) -> None:
        self.left_stick: Tuple[float, float] = (0.0, 0.0)
        self.right_stick: Tuple[float, float] = (0.0, 0.0)
        self.pressed: List[int] = []
        self.released: List[int] = []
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


def _make_region_dir(root: Path, rid: str = 'stoneville') -> Path:
    rdir = root / rid
    rdir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(77)
    img = np.full((256, 256, 3), 110, dtype=np.uint8)
    for _ in range(30):
        cv2.circle(
            img,
            (int(rng.integers(20, 236)), int(rng.integers(20, 236))),
            int(rng.integers(6, 20)),
            (int(rng.integers(50, 220)), int(rng.integers(50, 220)), int(rng.integers(50, 220))),
            -1,
        )
    cv2.imencode('.png', img)[1].tofile(str(rdir / '_map-frame.png'))
    (rdir / '_manifest.json').write_text(
        json.dumps(
            {
                'region_id': rid,
                'width': 256,
                'height': 256,
                'world_width': 256,
                'world_height': 256,
                'origin': [128.0, 128.0],
                'file': '_map-frame.png',
            }
        ),
        encoding='utf-8',
    )
    return rdir


class P1PurityAstTest(unittest.TestCase):
    """AST 零禁用依赖与 keyboard/mouse 零消息投递 API 门禁。"""

    def test_zero_forbidden_imports_and_no_message_apis_in_kb_mouse(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py'))) + [
            REPO_ROOT / 'start_nav.py',
            REPO_ROOT / 'start_flow.py',
            REPO_ROOT / 'make_shortcut.py',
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

        for fname in ('keyboard.py', 'mouse.py'):
            tree = ast.parse((REPO_ROOT / 'core' / 'input_ctrl' / fname).read_text(encoding='utf-8'))
            found = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_MSG_APIS:
                    found.append(node.attr)
                elif isinstance(node, ast.Name) and node.id in FORBIDDEN_MSG_APIS:
                    found.append(node.id)
            self.assertEqual(found, [], f'{fname} 不得引用消息投递 API: {found}')


class P13LiveClockAndCompensatedLoopTest(unittest.TestCase):
    """P1-3: 实机模式使用 wall-clock epoch + monotonic actual_dt，且主循环按截止时间补偿等待。"""

    def test_live_uses_wall_clock_and_measured_monotonic_dt_while_dry_run_uses_sim_clock(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            maps_root = tmp / 'maps'
            rdir = _make_region_dir(maps_root, 'stoneville')

            # 1. 实机模式（assist_mode 避免真实 SendInput）
            cfg_live = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=maps_root,
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=False,
                assist_mode=True,
                enable_hotkey_monitor=False,
            )
            wall_clock = {'t': 1_750_000_000.0}
            mono_clock = {'m': 100.0}

            with AutonomousCollectorApp(cfg_live) as app:
                app._wall_time_fn = lambda: wall_clock['t']
                app._mono_time_fn = lambda: mono_clock['m']
                app.start_collection({'stardust': 1}, now_ts=None)
                self.assertAlmostEqual(app.engine._started_at, 1_750_000_000.0, places=3)

                recorded: List[Tuple[float, float]] = []
                orig_step = app.engine.step

                def _spy_step(frame, is_foreground, dt_sec, now_ts):
                    recorded.append((dt_sec, now_ts))
                    return orig_step(frame, is_foreground=is_foreground, dt_sec=dt_sec, now_ts=now_ts)

                app.engine.step = _spy_step  # type: ignore[method-assign]
                frame = np.full((540, 960, 3), 90, dtype=np.uint8)

                # Tick 1：真实耗时 0.25s（调用方仍传默认标称 dt_sec=0.1）-> 应传入实测 0.25s 与 Unix epoch
                mono_clock['m'] += 0.25
                wall_clock['t'] += 0.25
                app.tick(frame_bgr=frame, is_foreground=True, dt_sec=0.1)

                # Tick 2：真实耗时 1.2s -> 应钳位至 0.5s
                mono_clock['m'] += 1.20
                wall_clock['t'] += 1.20
                app.tick(frame_bgr=frame, is_foreground=True, dt_sec=0.1)

                self.assertEqual(len(recorded), 2)
                self.assertAlmostEqual(recorded[0][0], 0.25, places=4)
                self.assertAlmostEqual(recorded[0][1], 1_750_000_000.25, places=3)
                self.assertAlmostEqual(recorded[1][0], 0.5, places=4)
                self.assertAlmostEqual(recorded[1][1], 1_750_000_001.45, places=3)

            # 2. dry_run 模式保持纯逻辑 _sim_clock 推进
            cfg_dry = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=maps_root,
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=True,
            )
            with AutonomousCollectorApp(cfg_dry) as app_dry:
                app_dry.start_collection({'stardust': 1}, now_ts=0.0)
                self.assertEqual(app_dry.engine._started_at, 0.0)
                app_dry.tick(dt_sec=0.1)
                self.assertAlmostEqual(app_dry._sim_clock, 0.1, places=6)

    def test_start_nav_live_loop_uses_deadline_compensated_estop_wait(self) -> None:
        # 校验 start_nav.py 实机循环调用 estop_event.wait(remaining) 而非盲 sleep(dt)
        waits: List[float] = []

        class _FakeEvent:
            def wait(self, timeout: float) -> bool:
                waits.append(float(timeout))
                return False

        fake_snap = SimpleNamespace(
            state=start_nav.TaskState.NAVIGATING,
            collected_counts={},
            target_counts={'stardust': 1},
            active_target_id='n1',
            pose=None,
            confidence_level=SimpleNamespace(value='HIGH'),
            replan_count=0,
            map_open_count=0,
            recovery_count=0,
            collections_succeeded=0,
            collections_depleted=0,
            collections_timeout=0,
            discovered_nodes_count=0,
            elapsed_sec=0.1,
            exit_reason='',
            assist_mode=True,
            turn_deg=None,
            turn_hint='',
            target_distance=None,
        )
        mono_vals = iter([
            10.0,   # last_hb_wall init
            10.0,   # tick 1 start
            10.04,  # now_wall after tick 1
            10.04,  # after tick 1 elapsed check (0.04s used of 0.10s -> wait ~0.06s)
            10.10,  # tick 2 start
            10.25,  # now_wall after tick 2
            10.25,  # after tick 2 elapsed check (0.15s >= 0.10s -> wait skipped)
        ])

        class _FakeApp:
            def __init__(self, _cfg):
                self.safety_guard = SimpleNamespace(is_stopped=False, stop_reason=None, estop_event=_FakeEvent())
                self.seed_stats = {}
                self.trace_file_path = None
                self.trace_truncated = False
                self.engine = SimpleNamespace(_snapshot=lambda _ts: fake_snap)
                self.start_ts_received = 'UNSET'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def has_game_window(self):
                return True

            def start_collection(self, target_counts, now_ts=None, allow_teleport=False):
                self.start_ts_received = now_ts
                return fake_snap

            def tick(self, dt_sec=0.1):
                return fake_snap

        with tempfile.TemporaryDirectory() as tmpdir:
            maps_root = Path(tmpdir) / 'maps'
            _make_region_dir(maps_root, 'stoneville')
            fake_holder: List[_FakeApp] = []

            def _make_app(cfg):
                inst = _FakeApp(cfg)
                fake_holder.append(inst)
                return inst

            with (
                patch.object(start_nav, 'AutonomousCollectorApp', side_effect=_make_app),
                patch.object(start_nav.time, 'monotonic', side_effect=lambda: next(mono_vals)),
                patch('builtins.print'),
                patch.object(sys, 'platform', 'win32'),
            ):
                rc = start_nav.main([
                    '--assist-mode',
                    '--goal', 'stardust=1',
                    '--maps-root', str(maps_root),
                    '--region', 'stoneville',
                    '--max-ticks', '2',
                    '--dt', '0.1',
                ])
            self.assertEqual(rc, 0)
            self.assertIsNone(fake_holder[0].start_ts_received, '实机启动应传 now_ts=None 以启用 wall-clock epoch')
            self.assertEqual(len(waits), 1, '超时帧不应再等待，首帧应按剩余时间等待')
            self.assertAlmostEqual(waits[0], 0.06, places=4)


class P14SafetyGuardAndFlowReleaseTest(unittest.TestCase):
    """P1-4: SafetyGuard 多回调自动释放、enforce_guard 急停优先级、可中断 tap_key、start_flow 窗口丢失释放。"""

    def test_executor_auto_wires_estop_release_and_supports_multiple_callbacks(self) -> None:
        ext_reasons: List[str] = []
        guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False, on_estop=ext_reasons.append)
        extra_reasons: List[str] = []
        guard.add_on_estop(extra_reasons.append)
        kb = Win32KeyboardDriver(send_input_fn=lambda n, _p, _c: n, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=lambda n, _p, _c: n, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)

        ok, _ = exe.execute_command(ControlCommand(move_vec=(0.0, 1.0), sprint=True), is_foreground=True)
        self.assertTrue(ok)
        self.assertEqual(kb.pressed_keys, {'W', 'SHIFT'})

        # 仅触发急停（不经过 execute_command）-> 立即经 on_estop 回调清空全部按键
        guard.trigger_estop('hotkey_VK_F12')
        self.assertEqual(kb.pressed_keys, set())
        self.assertEqual(ext_reasons, ['hotkey_VK_F12'])
        self.assertEqual(extra_reasons, ['hotkey_VK_F12'])

        guard.remove_on_estop(extra_reasons.append)
        guard.reset()
        guard.trigger_estop('second')
        self.assertEqual(extra_reasons, ['hotkey_VK_F12'])

    def test_enforce_guard_reports_estop_instead_of_window_not_foreground(self) -> None:
        pressed_vks = {VK_F12}
        guard = SafetyGuard(
            emergency_vks=(VK_F12,),
            key_state_fn=lambda vk: 0x8000 if vk in pressed_vks else 0,
            watch_signal_file=False,
        )
        kb = Win32KeyboardDriver(send_input_fn=lambda n, _p, _c: n, register_atexit=False, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb)
        kb.key_down('W')

        # 即使同时失焦，也必须准确归类为 estop 而非 window_not_foreground
        allowed, reason = exe.enforce_guard(is_foreground=False)
        self.assertFalse(allowed)
        self.assertTrue(reason.startswith('estop:'), f'期望 estop 原因，实际: {reason}')
        self.assertEqual(kb.pressed_keys, set())

    def test_tap_key_is_interrupted_immediately_by_estop_event(self) -> None:
        guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False)
        kb = Win32KeyboardDriver(send_input_fn=lambda n, _p, _c: n, register_atexit=False)
        SafeInputExecutor(safety_guard=guard, keyboard=kb)

        timer = threading.Timer(0.03, lambda: guard.trigger_estop('hotkey_VK_F12'))
        timer.start()
        t0 = time.monotonic()
        try:
            kb.tap_key('F', hold_sec=3.0)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, f'tap_key 未被 estop_event 立即中断，耗时={elapsed:.3f}s')
        self.assertEqual(kb.pressed_keys, set())

    def test_start_flow_live_check_releases_keys_on_window_not_found(self) -> None:
        win = SimpleNamespace(hwnd=111, pid=222, client_rect=(0, 0, 1920, 1080), is_foreground=True)
        capture = Mock()
        capture.locator.locate.side_effect = [win, WindowNotFoundError('gone')]
        guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False)

        with patch.object(start_flow, 'Win32KeyboardDriver') as kb_cls, patch.object(start_flow, 'Win32MouseDriver'):
            fake_kb = Win32KeyboardDriver(send_input_fn=lambda n, _p, _c: n, register_atexit=False, sleep_fn=lambda _: None)
            kb_cls.return_value = fake_kb
            live = start_flow.Live(capture, guard)
            # 确认启用了 weakref atexit 保护
            kb_cls.assert_called_once_with(register_atexit=True)
            fake_kb.key_down('W')
            self.assertIn('W', fake_kb.pressed_keys)
            with self.assertRaises(WindowNotFoundError):
                live.check()
            self.assertEqual(fake_kb.pressed_keys, set())


class P15MultiBackendInputAndPreflightTest(unittest.TestCase):
    """P1-5: UIPI 拦截回滚、XInput 映射/右摇杆回中、SerialHID/HwndMessage、weakref atexit、管理员预检与快捷方式。"""

    def test_uipi_return_zero_rolls_back_tracker_across_keyboard_mouse_and_hwnd(self) -> None:
        # 1. Win32KeyboardDriver
        kb = Win32KeyboardDriver(
            send_input_fn=lambda _n, _p, _cb: 0,
            register_atexit=False,
            sleep_fn=lambda _: None,
            last_error_fn=lambda: ERROR_ACCESS_DENIED,
        )
        self.assertFalse(kb.key_down('W'))
        self.assertEqual(kb.pressed_keys, set(), 'SendInput 返回 0 时必须回滚 KeyStateTracker')
        self.assertTrue(kb.uipi_blocked)
        self.assertEqual(kb.uipi_error_count, 1)
        self.assertEqual(kb.failed_dispatch_count, 1)

        kb_strict = Win32KeyboardDriver(
            send_input_fn=lambda _n, _p, _cb: 0,
            register_atexit=False,
            sleep_fn=lambda _: None,
            last_error_fn=lambda: ERROR_ACCESS_DENIED,
            raise_on_uipi=True,
        )
        with self.assertRaises(UIPIAccessDeniedError):
            kb_strict.key_down('W')
        self.assertEqual(kb_strict.pressed_keys, set())

        # 2. Win32MouseDriver
        ms = Win32MouseDriver(
            send_input_fn=lambda _n, _p, _cb: 0,
            sleep_fn=lambda _: None,
            last_error_fn=lambda: ERROR_ACCESS_DENIED,
        )
        self.assertEqual(ms.turn_yaw_deg(15.0), 0)
        self.assertTrue(ms.uipi_blocked)
        self.assertEqual(ms.uipi_error_count, 1)

        # 3. HwndMessageKeyboardDriver
        hkb = HwndMessageKeyboardDriver(
            hwnd=54321,
            post_message_fn=lambda _h, _m, _w, _l: 0,
            register_atexit=False,
            sleep_fn=lambda _: None,
            last_error_fn=lambda: ERROR_ACCESS_DENIED,
        )
        self.assertFalse(hkb.key_down('W'))
        self.assertEqual(hkb.pressed_keys, set())
        self.assertTrue(hkb.uipi_blocked)
        self.assertEqual(hkb.uipi_error_count, 1)

    def test_xinput_maps_action_buttons_and_recenters_right_stick_on_zero_yaw(self) -> None:
        pad = _MockGamepad()
        drv = XInputGamepadDriver(gamepad_obj=pad, register_atexit=False, sleep_fn=lambda _: None)
        guard = SafetyGuard(key_state_fn=lambda _: 0, watch_signal_file=False)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=drv, mouse=drv)

        # SPACE / F / M / SHIFT 均映射到对应 Xbox 按键
        for key_name in ('SPACE', 'F', 'M', 'SHIFT'):
            pad.pressed.clear()
            pad.released.clear()
            drv.tap_key(key_name, hold_sec=0.01)
            self.assertIn(XINPUT_BUTTON_MAP[key_name], pad.pressed)
            self.assertIn(XINPUT_BUTTON_MAP[key_name], pad.released)

        # 转向非零时右摇杆偏转，下一帧 yaw_delta_deg=0 时自动回中 (0.0, 0.0)
        exe.execute_command(ControlCommand(move_vec=(0.0, 1.0), yaw_delta_deg=-18.0, sprint=True), is_foreground=True)
        self.assertLess(pad.right_stick[0], 0.0)
        self.assertIn(XINPUT_BUTTON_MAP['SHIFT'], pad.pressed)

        exe.execute_command(ControlCommand(move_vec=(0.0, 1.0), yaw_delta_deg=0.0, sprint=False), is_foreground=True)
        self.assertEqual(pad.right_stick, (0.0, 0.0), 'yaw_delta_deg=0 时右摇杆必须自动回中')
        self.assertIn(XINPUT_BUTTON_MAP['SHIFT'], pad.released)

    def test_serial_hid_locks_hold_sec_pressed_keys_and_list_release_all(self) -> None:
        frames: List[bytes] = []
        sleeps: List[float] = []
        transport = SerialHIDTransport(port='COM9', write_fn=frames.append)
        kb = SerialHIDKeyboardDriver(
            transport=transport,
            register_atexit=False,
            sleep_fn=sleeps.append,
        )
        kb.key_down('W')
        self.assertEqual(kb.pressed_keys, {'W'})
        kb.tap_key('F', hold_sec=0.04)
        self.assertEqual(sleeps, [0.04], 'SerialHIDKeyboardDriver.tap_key 必须尊重 hold_sec')
        released = kb.release_all()
        self.assertIsInstance(released, list)
        self.assertEqual(released, ['W'])
        self.assertEqual(kb.pressed_keys, set())

        # 多线程并发发送保持逐行完整
        def _worker(tag: str) -> None:
            for i in range(25):
                transport.send_line(f'MM:{tag},{i}')

        t1 = threading.Thread(target=_worker, args=('1',))
        t2 = threading.Thread(target=_worker, args=('2',))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        decoded = [b.decode('ascii') for b in frames if b.startswith(b'MM:')]
        self.assertEqual(len(decoded), 50)
        self.assertTrue(all(line.endswith('\n') for line in decoded))

    def test_hwnd_set_hwnd_releases_old_window_keys_and_weakref_atexit_no_leak(self) -> None:
        posted: List[Tuple[int, int]] = []

        def _post(hwnd: int, msg: int, _wp: int, _lp: int) -> int:
            posted.append((hwnd, msg))
            return 1

        kb = HwndMessageKeyboardDriver(hwnd=100, post_message_fn=_post, register_atexit=False, sleep_fn=lambda _: None)
        kb.key_down('W')
        self.assertEqual(kb.pressed_keys, {'W'})
        kb.set_hwnd(200)
        self.assertEqual(kb.hwnd, 200)
        self.assertEqual(kb.pressed_keys, set())
        self.assertEqual(posted, [(100, WM_KEYDOWN), (100, WM_KEYUP)])

        # 所有驱动 register_atexit=True 均不得被 atexit 强引用泄漏
        refs = []
        d1 = Win32KeyboardDriver(send_input_fn=lambda n, _p, _c: n, register_atexit=True, sleep_fn=lambda _: None)
        d2 = XInputGamepadDriver(gamepad_obj=_MockGamepad(), register_atexit=True, sleep_fn=lambda _: None)
        d3 = SerialHIDKeyboardDriver(transport=SerialHIDTransport(write_fn=lambda b: len(b)), register_atexit=True, sleep_fn=lambda _: None)
        d4 = HwndMessageKeyboardDriver(hwnd=1, post_message_fn=_post, register_atexit=True, sleep_fn=lambda _: None)
        refs.extend([weakref.ref(d1), weakref.ref(d2), weakref.ref(d3), weakref.ref(d4)])
        del d1, d2, d3, d4
        gc.collect()
        self.assertTrue(all(r() is None for r in refs), 'register_atexit=True 存在强引用泄漏')

    def test_admin_preflight_and_make_shortcut_start_gui_run_as_admin(self) -> None:
        warn = start_nav.check_live_admin_preflight(
            dry_run=False,
            probe_live=False,
            assist_mode=False,
            platform='win32',
            is_admin_fn=lambda: False,
        )
        self.assertIsNotNone(warn)
        assert warn is not None
        self.assertIn('管理员', warn)
        self.assertIsNone(
            start_nav.check_live_admin_preflight(
                dry_run=False, probe_live=False, assist_mode=False, platform='win32', is_admin_fn=lambda: True
            )
        )
        self.assertIsNone(
            start_nav.check_live_admin_preflight(
                dry_run=True, probe_live=False, assist_mode=False, platform='win32', is_admin_fn=lambda: False
            )
        )
        self.assertIsNone(
            start_nav.check_live_admin_preflight(
                dry_run=False, probe_live=False, assist_mode=True, platform='win32', is_admin_fn=lambda: False
            )
        )

        # make_shortcut 指向 start_gui.py 且 enable_lnk_run_as_admin 正确置位 0x15 |= 0x20
        self.assertEqual(make_shortcut.TARGET_SCRIPT, 'start_gui.py')
        with tempfile.TemporaryDirectory() as tmpdir:
            lnk = Path(tmpdir) / 'test.lnk'
            header = bytearray(0x4C)
            header[0] = 0x4C
            lnk.write_bytes(bytes(header))
            make_shortcut.enable_lnk_run_as_admin(lnk)
            updated = lnk.read_bytes()
            self.assertEqual(updated[0x15] & 0x20, 0x20)


class P16ReceiptPreflightTest(unittest.TestCase):
    """P1-6: 实机非领航按键采集缺少 receipt 模板时快速失败，已标定/领航/干跑正常放行。"""

    def test_live_start_collection_fails_fast_without_receipt_and_passes_when_calibrated(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            maps_root = tmp / 'maps'
            rdir = _make_region_dir(maps_root, 'stoneville')

            # 1. 默认 configs/collectible_profiles.json 无 stardust receipt -> 实机非领航应快速失败
            cfg_uncal = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=maps_root,
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=False,
                assist_mode=False,
                enable_hotkey_monitor=False,
                require_pickup_receipt=True,
            )
            with AutonomousCollectorApp(cfg_uncal) as app:
                self.assertEqual(app.find_uncalibrated_key_materials({'stardust': 2}), ['stardust'])
                with self.assertRaisesRegex(ValueError, 'receipt'):
                    app.start_collection({'stardust': 2})

            # 2. 配置 calibrated receipt 后放行
            rec_img = np.full((540, 960, 3), 90, dtype=np.uint8)
            cv2.putText(rec_img, 'Stardust +1', (15, 40), 0, 0.8, (245, 245, 245), 2)
            cv2.imencode('.png', rec_img)[1].tofile(str(tmp / 'stardust_receipt.png'))
            prof = json.loads((REPO_ROOT / 'configs' / 'collectible_profiles.json').read_text(encoding='utf-8'))
            prof['profiles']['stardust']['receipt'] = {
                'file': 'stardust_receipt.png',
                'rect': [10, 12, 180, 45],
                'quantity': 1,
            }
            prof_path = tmp / 'profiles_calibrated.json'
            prof_path.write_text(json.dumps(prof), encoding='utf-8')

            cfg_cal = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=maps_root,
                profiles_path=prof_path,
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=False,
                assist_mode=False,
                enable_hotkey_monitor=False,
                require_pickup_receipt=True,
            )
            with AutonomousCollectorApp(cfg_cal) as app_cal:
                self.assertEqual(app_cal.find_uncalibrated_key_materials({'stardust': 2}), [])
                snap = app_cal.start_collection({'stardust': 2})
                self.assertEqual(snap.target_counts, {'stardust': 2})

            # 3. assist_mode / require_pickup_receipt=False 放行
            cfg_assist = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=maps_root,
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=False,
                assist_mode=True,
                enable_hotkey_monitor=False,
            )
            with AutonomousCollectorApp(cfg_assist) as app_assist:
                snap_a = app_assist.start_collection({'stardust': 2})
                self.assertEqual(snap_a.target_counts, {'stardust': 2})


if __name__ == '__main__':
    unittest.main()
