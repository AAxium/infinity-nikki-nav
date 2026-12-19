"""P4-01 单元测试：Win32 SendInput 扫描码键鼠驱动、防粘滞追踪与安全熔断门控（100% Mock，零物理输入）。"""
from __future__ import annotations

import ast
import ctypes
from pathlib import Path
from typing import Any, List, Tuple
import unittest

from core.contracts import ControlCommand
from core.input_ctrl import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
    SCAN_CODES,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.safety import SafetyGuard, VK_F12

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class _MockSendInputRecorder:
    """无害记录所有模拟 SendInput 调用的测试桩（绝不向真实桌面发送任何物理事件）。"""

    def __init__(self) -> None:
        self.events: List[Tuple[str, Any]] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        assert cb_size == ctypes.sizeof(INPUT)
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.events.append((
                'KEY',
                {
                    'wVk': int(inp.ki.wVk),
                    'wScan': int(inp.ki.wScan),
                    'dwFlags': int(inp.ki.dwFlags),
                },
            ))
        elif inp.type == INPUT_MOUSE:
            self.events.append((
                'MOUSE',
                {
                    'dx': int(inp.mi.dx),
                    'dy': int(inp.mi.dy),
                    'dwFlags': int(inp.mi.dwFlags),
                },
            ))
        return int(n_inputs)

    def clear(self) -> None:
        self.events.clear()


class P401PurityAstTest(unittest.TestCase):
    """AST 门禁：确保 core/ 零禁用依赖，且键鼠驱动严禁使用 PostMessage/SendMessage。"""

    def test_core_zero_forbidden_imports_and_no_postmessage(self) -> None:
        core_dir = REPO_ROOT / 'core'
        violations = []
        for py_file in sorted(core_dir.rglob('*.py')):
            src = py_file.read_text(encoding='utf-8')
            tree = ast.parse(src, filename=str(py_file))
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

        for fname in ('keyboard.py', 'mouse.py'):
            tree = ast.parse((core_dir / 'input_ctrl' / fname).read_text(encoding='utf-8'))
            forbidden_calls = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in {'PostMessage', 'PostMessageW', 'PostMessageA', 'SendMessage', 'SendMessageW', 'SendMessageA'}:
                    forbidden_calls.append(node.attr)
                elif isinstance(node, ast.Name) and node.id in {'PostMessage', 'PostMessageW', 'PostMessageA', 'SendMessage', 'SendMessageW', 'SendMessageA'}:
                    forbidden_calls.append(node.id)
            self.assertEqual(forbidden_calls, [], f'{fname} 禁止调用消息投递 API: {forbidden_calls}')


class KeyboardAndMouseDriverTest(unittest.TestCase):
    """扫描码结构、差量移动、视角转向限幅与客户区归一化点击测试。"""

    def test_scancode_encoding_idempotency_and_differential_movement(self) -> None:
        rec = _MockSendInputRecorder()
        kb = Win32KeyboardDriver(send_input_fn=rec, register_atexit=False, sleep_fn=lambda _: None)

        # 按下 W 与 D，重复按 W 幂等忽略
        kb.set_movement_keys({'W', 'D'})
        self.assertEqual(kb.pressed_keys, {'W', 'D'})
        self.assertFalse(kb.key_down('W'))
        self.assertEqual(len(rec.events), 2)
        for kind, ev in rec.events:
            self.assertEqual(kind, 'KEY')
            self.assertEqual(ev['wVk'], 0)
            self.assertTrue(ev['dwFlags'] & KEYEVENTF_SCANCODE)
            self.assertFalse(ev['dwFlags'] & KEYEVENTF_KEYUP)

        # 差量切换 {W, D} -> {W, A}：仅释放 D 并按下 A，保持 W 不断触
        rec.clear()
        released, pressed = kb.set_movement_keys({'W', 'A'})
        self.assertEqual(released, ['D'])
        self.assertEqual(pressed, ['A'])
        self.assertEqual(kb.pressed_keys, {'W', 'A'})
        self.assertEqual(len(rec.events), 2)
        # 第一条为 D KEYUP，第二条为 A KEYDOWN
        self.assertEqual(rec.events[0][1]['wScan'], SCAN_CODES['D'])
        self.assertTrue(rec.events[0][1]['dwFlags'] & KEYEVENTF_KEYUP)
        self.assertEqual(rec.events[1][1]['wScan'], SCAN_CODES['A'])
        self.assertFalse(rec.events[1][1]['dwFlags'] & KEYEVENTF_KEYUP)

        # 扩展键（UP）必须携带 KEYEVENTF_EXTENDEDKEY
        rec.clear()
        kb.key_down('UP')
        self.assertTrue(rec.events[0][1]['dwFlags'] & KEYEVENTF_EXTENDEDKEY)
        self.assertTrue(rec.events[0][1]['dwFlags'] & KEYEVENTF_SCANCODE)

        # release_all 清空全部按键
        rec.clear()
        rel_all = kb.release_all()
        self.assertEqual(set(rel_all), {'W', 'A', 'UP'})
        self.assertEqual(kb.pressed_keys, set())
        self.assertEqual(len(rec.events), 3)

    def test_failed_absolute_move_prevents_click(self) -> None:
        calls = []
        mouse = Win32MouseDriver(
            send_input_fn=lambda *args: calls.append(args) or 0,
            virtual_screen_fn=lambda: (0, 0, 1920, 1080),
        )
        with self.assertRaisesRegex(RuntimeError, "SendInput"):
            mouse.click_at_norm(226, 259, (0, 0, 1920, 1080))
        self.assertEqual(len(calls), 1)

    def test_mouse_yaw_clamping_and_norm_click_mapping(self) -> None:
        rec = _MockSendInputRecorder()
        mouse = Win32MouseDriver(
            send_input_fn=rec,
            pixels_per_deg=6.0,
            max_step_pixels=120,
            virtual_screen_fn=lambda: (0, 0, 1920, 1080),
            sleep_fn=lambda _: None,
        )

        # 正常角度换算：+10° -> +60 px，-5° -> -30 px
        dx_pos = mouse.turn_yaw_deg(10.0)
        dx_neg = mouse.turn_yaw_deg(-5.0)
        self.assertEqual(dx_pos, 60)
        self.assertEqual(dx_neg, -30)
        self.assertEqual(rec.events[0][1]['dx'], 60)
        self.assertEqual(rec.events[1][1]['dx'], -30)

        # 超大角度限幅：+45° * 6 = 270 -> 钳位至 +120 px，防视角甩飞
        dx_clamped = mouse.turn_yaw_deg(45.0)
        self.assertEqual(dx_clamped, 120)
        self.assertEqual(rec.events[2][1]['dx'], 120)

        # 960x540 归一化坐标到客户区 (100, 50, 1060, 590)（960x540 客户区）精确映射
        rec.clear()
        sx, sy = mouse.click_at_norm(480.0, 270.0, client_rect=(100, 50, 1060, 590))
        self.assertEqual((sx, sy), (580, 320))
        # move + left_down + left_up 共 3 条 MOUSE 事件
        self.assertEqual(len(rec.events), 3)


class SafeInputExecutorFuseTest(unittest.TestCase):
    """安全熔断与防粘滞硬门禁测试：急停 / 失焦 / 低置信度停车三种工况全验证。"""

    def _make_running_executor(self):
        rec = _MockSendInputRecorder()
        pressed_vks = set()
        guard = SafetyGuard(
            emergency_vks=(VK_F12,),
            key_state_fn=lambda vk: 0x8000 if vk in pressed_vks else 0,
        )
        kb = Win32KeyboardDriver(send_input_fn=rec, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=rec, pixels_per_deg=6.0, sleep_fn=lambda _: None)
        executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)

        # 角色正常前台奔跑（按住 W + SHIFT）
        ok, _ = executor.execute_command(
            ControlCommand(move_vec=(0.0, 1.0), sprint=True),
            is_foreground=True,
            should_halt_movement=False,
        )
        self.assertTrue(ok)
        self.assertEqual(kb.pressed_keys, {'W', 'SHIFT'})
        rec.clear()
        return executor, guard, kb, rec, pressed_vks

    def _assert_all_released_and_blocked(
        self,
        executor: SafeInputExecutor,
        kb: Win32KeyboardDriver,
        rec: _MockSendInputRecorder,
        is_foreground: bool,
        should_halt: bool,
    ) -> None:
        # 触发门控后应立即释放 W 与 SHIFT
        allowed, reason = executor.execute_command(
            ControlCommand(move_vec=(0.0, 1.0), yaw_delta_deg=15.0, sprint=True),
            is_foreground=is_foreground,
            should_halt_movement=should_halt,
        )
        self.assertFalse(allowed)
        self.assertTrue(len(reason) > 0)
        self.assertEqual(kb.pressed_keys, set())

        # 检查发送的事件仅包含 W 与 SHIFT 的 KEYUP，无任何新的 KEYDOWN 或 MOUSE 事件
        self.assertEqual(len(rec.events), 2)
        released_scans = set()
        for kind, ev in rec.events:
            self.assertEqual(kind, 'KEY')
            self.assertTrue(ev['dwFlags'] & KEYEVENTF_KEYUP)
            released_scans.add(ev['wScan'])
        self.assertEqual(released_scans, {SCAN_CODES['W'], SCAN_CODES['SHIFT']})

        # 后续继续尝试移动与转向应产生 0 条事件
        rec.clear()
        allowed2, _ = executor.execute_command(
            ControlCommand(move_vec=(1.0, 1.0), yaw_delta_deg=20.0, jump=True),
            is_foreground=is_foreground,
            should_halt_movement=should_halt,
        )
        self.assertFalse(allowed2)
        self.assertEqual(rec.events, [])

    def test_fuse_on_f12_estop(self) -> None:
        executor, guard, kb, rec, pressed_vks = self._make_running_executor()
        pressed_vks.add(VK_F12)
        guard.poll_once()
        self.assertTrue(guard.is_stopped)
        self._assert_all_released_and_blocked(executor, kb, rec, is_foreground=True, should_halt=False)

    def test_fuse_on_window_unfocused(self) -> None:
        executor, _, kb, rec, _ = self._make_running_executor()
        self._assert_all_released_and_blocked(executor, kb, rec, is_foreground=False, should_halt=False)

    def test_fuse_on_localization_low_confidence_halt(self) -> None:
        executor, _, kb, rec, _ = self._make_running_executor()
        self._assert_all_released_and_blocked(executor, kb, rec, is_foreground=True, should_halt=True)


if __name__ == '__main__':
    unittest.main()
