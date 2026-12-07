"""Windows 原生 SendInput 硬件扫描码键盘驱动、防粘滞状态追踪与安全门控执行器。

硬约束：
  - 零 ok-script、零 pynput、零 PySide6 依赖
  - 严禁使用 PostMessage / SendMessage（UE5 仅响应硬件级 SendInput 扫描码）
  - 任何急停 / 失焦 / 低置信度停车信号触发时，毫秒级自动释放全部已按按键
"""
from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
import weakref

from core.contracts import ControlCommand
from core.safety import SafetyGuard

# 兼容 32/64 位 Windows 的 ULONG_PTR
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

INPUT_MOUSE: int = 0
INPUT_KEYBOARD: int = 1
INPUT_HARDWARE: int = 2

KEYEVENTF_EXTENDEDKEY: int = 0x0001
KEYEVENTF_KEYUP: int = 0x0002
KEYEVENTF_UNICODE: int = 0x0004
KEYEVENTF_SCANCODE: int = 0x0008

MOUSEEVENTF_MOVE: int = 0x0001
MOUSEEVENTF_LEFTDOWN: int = 0x0002
MOUSEEVENTF_LEFTUP: int = 0x0004
MOUSEEVENTF_RIGHTDOWN: int = 0x0008
MOUSEEVENTF_RIGHTUP: int = 0x0010
MOUSEEVENTF_MIDDLEDOWN: int = 0x0020
MOUSEEVENTF_MIDDLEUP: int = 0x0040
MOUSEEVENTF_VIRTUALDESK: int = 0x4000
MOUSEEVENTF_ABSOLUTE: int = 0x8000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', wintypes.LONG),
        ('dy', wintypes.LONG),
        ('mouseData', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ('uMsg', wintypes.DWORD),
        ('wParamL', wintypes.WORD),
        ('wParamH', wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ('mi', MOUSEINPUT),
        ('ki', KEYBDINPUT),
        ('hi', HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ('_u',)
    _fields_ = [
        ('type', wintypes.DWORD),
        ('_u', _INPUT_UNION),
    ]


SendInputFn = Callable[[int, Any, int], int]


def default_send_input(n_inputs: int, p_inputs: Any, cb_size: int) -> int:
    """默认 Win32 user32.SendInput 绑定。"""
    return int(ctypes.windll.user32.SendInput(int(n_inputs), p_inputs, int(cb_size)))


# IBM PC AT Set-1 硬件扫描码映射（兼容无限暖暖 UE5 输入管线）
SCAN_CODES: Dict[str, int] = {
    'ESC': 0x01,
    '1': 0x02,
    '2': 0x03,
    '3': 0x04,
    '4': 0x05,
    '5': 0x06,
    '6': 0x07,
    '7': 0x08,
    '8': 0x09,
    '9': 0x0A,
    '0': 0x0B,
    'TAB': 0x0F,
    'Q': 0x10,
    'W': 0x11,
    'E': 0x12,
    'R': 0x13,
    'T': 0x14,
    'ENTER': 0x1C,
    'CTRL': 0x1D,
    'LCTRL': 0x1D,
    'A': 0x1E,
    'S': 0x1F,
    'D': 0x20,
    'F': 0x21,
    'G': 0x22,
    'SHIFT': 0x2A,
    'LSHIFT': 0x2A,
    'Z': 0x2C,
    'X': 0x2D,
    'C': 0x2E,
    'V': 0x2F,
    'B': 0x30,
    'N': 0x31,
    'M': 0x32,
    'RSHIFT': 0x36,
    'ALT': 0x38,
    'LALT': 0x38,
    'SPACE': 0x39,
    'CAPSLOCK': 0x3A,
    'F12': 0x58,
    # 扩展键（需附加 KEYEVENTF_EXTENDEDKEY）
    'UP': 0x48,
    'LEFT': 0x4B,
    'RIGHT': 0x4D,
    'END': 0x4F,
    'DOWN': 0x50,
}

EXTENDED_KEYS: Set[str] = {'UP', 'DOWN', 'LEFT', 'RIGHT', 'END'}

MOVEMENT_KEYS: Set[str] = {'W', 'A', 'S', 'D', 'SHIFT'}

_KEY_ALIASES: Dict[str, str] = {
    'ESCAPE': 'ESC',
    'RETURN': 'ENTER',
    ' ': 'SPACE',
    'CONTROL': 'CTRL',
    'LCONTROL': 'LCTRL',
}


def normalize_key_name(key: str) -> str:
    """将逻辑按键名归一化为标准大写键名并校验扫描码支持。"""
    raw = str(key).strip().upper()
    norm = _KEY_ALIASES.get(raw, raw)
    if norm not in SCAN_CODES:
        raise ValueError(f'不支持的逻辑按键名: {key!r}')
    return norm


def build_key_input(key: str, key_up: bool = False) -> INPUT:
    """构造硬件扫描码模式的 Win32 INPUT 结构体。"""
    norm = normalize_key_name(key)
    scan_code = SCAN_CODES[norm]
    flags = KEYEVENTF_SCANCODE
    if norm in EXTENDED_KEYS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(
            wVk=0,
            wScan=scan_code,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        ),
    )


class KeyStateTracker:
    """线程安全的按键状态追踪器（提供幂等保护与防粘滞全释放）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pressed: Set[str] = set()

    @property
    def pressed_keys(self) -> Set[str]:
        with self._lock:
            return set(self._pressed)

    def is_pressed(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            return norm in self._pressed

    def mark_down(self, key: str) -> bool:
        """若按键尚未按下则标记为 DOWN 并返回 True；已按下则幂等返回 False。"""
        norm = normalize_key_name(key)
        with self._lock:
            if norm in self._pressed:
                return False
            self._pressed.add(norm)
            return True

    def mark_up(self, key: str) -> bool:
        """若按键处于 DOWN 则移除并返回 True；未按下则安全忽略返回 False。"""
        norm = normalize_key_name(key)
        with self._lock:
            if norm not in self._pressed:
                return False
            self._pressed.remove(norm)
            return True

    def pop_all(self) -> List[str]:
        """原子清空并返回当前所有处于 DOWN 状态的按键列表。"""
        with self._lock:
            keys = sorted(self._pressed)
            self._pressed.clear()
            return keys


class Win32KeyboardDriver:
    """基于 Win32 SendInput 扫描码的防粘滞键盘驱动。"""

    def __init__(
        self,
        send_input_fn: Optional[SendInputFn] = None,
        register_atexit: bool = True,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._send_input: SendInputFn = send_input_fn or default_send_input
        self._tracker = KeyStateTracker()
        self._sleep = sleep_fn
        self._lock = threading.RLock()

        if register_atexit:
            ref = weakref.ref(self)

            def _cleanup() -> None:
                inst = ref()
                if inst is not None:
                    try:
                        inst.release_all()
                    except Exception:
                        pass

            atexit.register(_cleanup)

    @property
    def tracker(self) -> KeyStateTracker:
        return self._tracker

    @property
    def pressed_keys(self) -> Set[str]:
        return self._tracker.pressed_keys

    def _dispatch(self, inp: INPUT) -> int:
        arr = (INPUT * 1)(inp)
        return int(self._send_input(1, ctypes.byref(arr), ctypes.sizeof(INPUT)))

    def key_down(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_down(norm):
                return False
            self._dispatch(build_key_input(norm, key_up=False))
            return True

    def key_up(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_up(norm):
                return False
            self._dispatch(build_key_input(norm, key_up=True))
            return True

    def tap_key(self, key: str, hold_sec: float = 0.05) -> None:
        norm = normalize_key_name(key)
        self.key_down(norm)
        try:
            if hold_sec > 0.0:
                self._sleep(float(hold_sec))
        finally:
            self.key_up(norm)

    def set_movement_keys(self, desired_keys: Iterable[str]) -> Tuple[List[str], List[str]]:
        """差量更新移动方向键（W/A/S/D/SHIFT）：仅释放不再需要的键并按下新增键，保持不变键不断触。"""
        desired_norm = {normalize_key_name(k) for k in desired_keys}
        with self._lock:
            current_move = self._tracker.pressed_keys & MOVEMENT_KEYS
            to_release = sorted(current_move - desired_norm)
            to_press = sorted(desired_norm - current_move)
            for k in to_release:
                self.key_up(k)
            for k in to_press:
                self.key_down(k)
            return to_release, to_press

    def release_all(self) -> List[str]:
        """立即释放所有处于 DOWN 状态的按键并返回已释放按键列表。"""
        with self._lock:
            keys = self._tracker.pop_all()
            for k in keys:
                self._dispatch(build_key_input(k, key_up=True))
            return keys


class SafeInputExecutor:
    """硬绑定 SafetyGuard、前台焦点与定位置信度停车的受控输入执行器。"""

    def __init__(
        self,
        safety_guard: SafetyGuard,
        keyboard: Win32KeyboardDriver,
        mouse: Any = None,
        move_deadzone: float = 0.15,
    ) -> None:
        self._safety_guard: SafetyGuard = safety_guard
        self._keyboard: Win32KeyboardDriver = keyboard
        self._mouse = mouse
        self._move_deadzone: float = float(move_deadzone)

    @property
    def safety_guard(self) -> SafetyGuard:
        return self._safety_guard

    @property
    def keyboard(self) -> Win32KeyboardDriver:
        return self._keyboard

    @property
    def mouse(self) -> Any:
        return self._mouse

    def enforce_guard(
        self,
        is_foreground: bool,
        should_halt_movement: bool = False,
    ) -> Tuple[bool, str]:
        """强安全门控：急停/失焦/低置信度停车任一命中即毫秒级 release_all() 并阻断输入。"""
        if self._safety_guard.is_stopped:
            self._keyboard.release_all()
            return False, f'estop:{self._safety_guard.stop_reason or "stopped"}'
        if not is_foreground or not self._safety_guard.is_action_allowed(is_foreground):
            self._keyboard.release_all()
            return False, 'window_not_foreground'
        if should_halt_movement:
            self._keyboard.release_all()
            return False, 'localization_halt'
        return True, 'ok'

    def execute_command(
        self,
        cmd: ControlCommand,
        is_foreground: bool,
        should_halt_movement: bool = False,
    ) -> Tuple[bool, str]:
        """受控执行一条 ControlCommand；门控不通过时严格拒绝发送任何键鼠事件。"""
        if cmd.emergency_stop:
            self._safety_guard.trigger_estop(cmd.reason or 'command_estop')

        allowed, reason = self.enforce_guard(
            is_foreground=is_foreground,
            should_halt_movement=should_halt_movement,
        )
        if not allowed:
            return False, reason

        side, front = float(cmd.move_vec[0]), float(cmd.move_vec[1])
        desired: Set[str] = set()
        if front > self._move_deadzone:
            desired.add('W')
        elif front < -self._move_deadzone:
            desired.add('S')
        if side > self._move_deadzone:
            desired.add('D')
        elif side < -self._move_deadzone:
            desired.add('A')
        if cmd.sprint and desired:
            desired.add('SHIFT')

        self._keyboard.set_movement_keys(desired)

        if self._mouse is not None and abs(float(cmd.yaw_delta_deg)) > 1e-4:
            self._mouse.turn_yaw_deg(float(cmd.yaw_delta_deg))

        if cmd.jump:
            self._keyboard.tap_key('SPACE', hold_sec=0.04)

        if cmd.interact_key:
            self._keyboard.tap_key(cmd.interact_key, hold_sec=0.05)

        return True, 'executed'
