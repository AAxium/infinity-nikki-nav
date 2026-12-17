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
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
import weakref

from core.contracts import ControlCommand
from core.safety import SafetyGuard

ERROR_ACCESS_DENIED: int = 5


class UIPIAccessDeniedError(PermissionError):
    """Win32 输入被 UIPI（ERROR_ACCESS_DENIED=5）拦截，通常因游戏以管理员运行而脚本未提权。"""


def _default_last_error() -> int:
    try:
        err = int(ctypes.get_last_error())
        if err:
            return err
        if sys.platform == 'win32':
            return int(ctypes.windll.kernel32.GetLastError())
    except Exception:
        pass
    return 0


def _register_weak_release(instance: Any) -> Callable[[], None]:
    """注册弱引用 atexit 释放钩子，避免驱动实例被 atexit 强引用泄漏。"""
    ref = weakref.ref(instance)

    def _cleanup() -> None:
        inst = ref()
        if inst is not None:
            try:
                inst.release_all()
            except Exception:
                pass

    atexit.register(_cleanup)
    return _cleanup


# 标准 Xbox 360 (XUSB) 手柄按键位掩码（零外部库常量定义，与 vgamepad.XUSB_BUTTON 对齐）
XINPUT_BUTTON_MAP: Dict[str, int] = {
    'SPACE': 0x1000,   # XUSB_GAMEPAD_A (跳跃)
    'F': 0x4000,       # XUSB_GAMEPAD_X (交互/采集)
    'M': 0x0020,       # XUSB_GAMEPAD_BACK (地图)
    'SHIFT': 0x0200,   # XUSB_GAMEPAD_RIGHT_SHOULDER (冲刺/闪避)
    'ESC': 0x2000,     # XUSB_GAMEPAD_B (取消/返回)
}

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


# Windows LONG 和 DWORD 均为 32 位，Linux 离线回放不能使用宿主机的 long 宽度。
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', ctypes.c_int32),
        ('dy', ctypes.c_int32),
        ('mouseData', ctypes.c_uint32),
        ('dwFlags', ctypes.c_uint32),
        ('time', ctypes.c_uint32),
        ('dwExtraInfo', ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', ctypes.c_uint32),
        ('time', ctypes.c_uint32),
        ('dwExtraInfo', ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ('uMsg', ctypes.c_uint32),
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
        ('type', ctypes.c_uint32),
        ('_u', _INPUT_UNION),
    ]


SendInputFn = Callable[[int, Any, int], int]


_USER32_LAST_ERROR = None


def default_send_input(n_inputs: int, p_inputs: Any, cb_size: int) -> int:
    """默认 Win32 user32.SendInput 绑定（显式声明 64 位参数类型并使用 use_last_error 捕获 UIPI 错误码）。"""
    global _USER32_LAST_ERROR
    if sys.platform == 'win32':
        if _USER32_LAST_ERROR is None:
            _USER32_LAST_ERROR = ctypes.WinDLL('user32', use_last_error=True)
        fn = _USER32_LAST_ERROR.SendInput
        ctypes.set_last_error(0)
    else:
        fn = ctypes.windll.user32.SendInput
    fn.argtypes = (wintypes.UINT, ctypes.c_void_p, ctypes.c_int)
    fn.restype = wintypes.UINT
    return int(fn(int(n_inputs), p_inputs, int(cb_size)))


# 标准 Win32 虚拟键码映射（用于 dev_compat 与 hwnd_msg 通道）
VIRTUAL_KEY_CODES: Dict[str, int] = {
    'ESC': 0x1B,
    '1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34, '5': 0x35,
    '6': 0x36, '7': 0x37, '8': 0x38, '9': 0x39, '0': 0x30,
    'TAB': 0x09,
    'Q': 0x51, 'W': 0x57, 'E': 0x45, 'R': 0x52, 'T': 0x54,
    'ENTER': 0x0D,
    'CTRL': 0x11, 'LCTRL': 0xA2,
    'A': 0x41, 'S': 0x53, 'D': 0x44, 'F': 0x46, 'G': 0x47,
    'SHIFT': 0x10, 'LSHIFT': 0xA0, 'RSHIFT': 0xA1,
    'Z': 0x5A, 'X': 0x58, 'C': 0x43, 'V': 0x56, 'B': 0x42, 'N': 0x4E, 'M': 0x4D,
    'ALT': 0x12, 'LALT': 0xA4,
    'SPACE': 0x20,
    'CAPSLOCK': 0x14,
    'F12': 0x7B,
    'UP': 0x26, 'LEFT': 0x25, 'RIGHT': 0x27, 'END': 0x23, 'DOWN': 0x28,
}

WM_KEYDOWN: int = 0x0100
WM_KEYUP: int = 0x0101
SUPPORTED_INPUT_BACKENDS: Tuple[str, ...] = ('scancode', 'dev_compat', 'hwnd_msg', 'xinput', 'serial_hid')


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
    """构造硬件扫描码模式的 Win32 INPUT 结构体（40 字节 64 位对齐）。"""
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


def build_dev_compat_key_input(key: str, key_up: bool = False) -> INPUT:
    """构造 Dev 兼容模式的 Win32 INPUT 结构体（同时填充 wVk 虚拟键码与 MapVirtualKeyW 扫描码）。"""
    norm = normalize_key_name(key)
    vk = VIRTUAL_KEY_CODES[norm]
    scan_code = SCAN_CODES[norm]
    try:
        mapped = int(ctypes.windll.user32.MapVirtualKeyW(vk, 0))
        if mapped > 0:
            scan_code = mapped
    except Exception:
        pass
    flags = 0
    if norm in EXTENDED_KEYS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(
            wVk=vk,
            wScan=scan_code,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        ),
    )


def build_hwnd_key_lparam(key: str, key_up: bool = False) -> int:
    """构造带硬件扫描码位段的 WM_KEYDOWN / WM_KEYUP lParam。"""
    norm = normalize_key_name(key)
    scan_code = SCAN_CODES[norm]
    lparam = 1 | ((scan_code & 0xFF) << 16)
    if norm in EXTENDED_KEYS:
        lparam |= 1 << 24
    if key_up:
        lparam |= (1 << 30) | (1 << 31)
    return lparam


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
        mode: str = 'scancode',
        abort_event: Optional[threading.Event] = None,
        last_error_fn: Optional[Callable[[], int]] = None,
        raise_on_uipi: bool = False,
    ) -> None:
        self._send_input: SendInputFn = send_input_fn or default_send_input
        self._mode: str = str(mode or 'scancode').strip().lower()
        self._tracker = KeyStateTracker()
        self._sleep = sleep_fn
        self._abort_event: Optional[threading.Event] = abort_event
        self._last_error_fn: Callable[[], int] = last_error_fn or _default_last_error
        self._raise_on_uipi: bool = bool(raise_on_uipi)
        self._failed_dispatch_count: int = 0
        self._uipi_error_count: int = 0
        self._uipi_blocked: bool = False
        self._last_dispatch_error: Optional[str] = None
        self._lock = threading.RLock()

        if register_atexit:
            _register_weak_release(self)

    @property
    def tracker(self) -> KeyStateTracker:
        return self._tracker

    @property
    def pressed_keys(self) -> Set[str]:
        return self._tracker.pressed_keys

    @property
    def failed_dispatch_count(self) -> int:
        return self._failed_dispatch_count

    @property
    def uipi_error_count(self) -> int:
        return self._uipi_error_count

    @property
    def uipi_blocked(self) -> bool:
        return self._uipi_blocked

    @property
    def last_dispatch_error(self) -> Optional[str]:
        return self._last_dispatch_error

    def set_abort_event(self, event: Optional[threading.Event]) -> None:
        self._abort_event = event

    def _wait_hold(self, hold_sec: float, abort_event: Optional[threading.Event] = None) -> None:
        sec = float(hold_sec)
        if sec <= 0.0:
            return
        ev = abort_event or self._abort_event
        if ev is not None:
            if self._sleep is time.sleep:
                ev.wait(sec)
                return
            if ev.is_set():
                return
        self._sleep(sec)

    def _record_dispatch_failure(self, op: str, key: str, *, allow_raise: bool = True) -> None:
        self._failed_dispatch_count += 1
        err_code = 0
        try:
            err_code = int(self._last_error_fn())
        except Exception:
            err_code = 0
        if err_code == ERROR_ACCESS_DENIED:
            first_uipi = not self._uipi_blocked
            self._uipi_blocked = True
            self._uipi_error_count += 1
            msg = (
                f'Win32 SendInput 被 UIPI 拦截 (ERROR_ACCESS_DENIED=5, op={op}, key={key})：'
                '游戏可能以管理员权限运行，请使用管理员终端或 make_shortcut.py --run-as-admin 启动。'
            )
            self._last_dispatch_error = msg
            if first_uipi:
                print(f'[UIPI警告] {msg}', file=sys.stderr)
            if allow_raise and self._raise_on_uipi:
                raise UIPIAccessDeniedError(msg)
        else:
            self._last_dispatch_error = f'Win32 SendInput 返回 0 (last_error={err_code}, op={op}, key={key})'

    def _build_input(self, key: str, key_up: bool = False) -> INPUT:
        if self._mode == 'dev_compat':
            return build_dev_compat_key_input(key, key_up=key_up)
        return build_key_input(key, key_up=key_up)

    def _dispatch(self, inp: INPUT) -> int:
        arr = (INPUT * 1)(inp)
        return int(self._send_input(1, ctypes.byref(arr), ctypes.sizeof(INPUT)))

    def key_down(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_down(norm):
                return False
            sent = self._dispatch(self._build_input(norm, key_up=False))
            if sent <= 0:
                self._tracker.mark_up(norm)
                self._record_dispatch_failure('key_down', norm, allow_raise=True)
                return False
            return True

    def key_up(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_up(norm):
                return False
            sent = self._dispatch(self._build_input(norm, key_up=True))
            if sent <= 0:
                self._record_dispatch_failure('key_up', norm, allow_raise=True)
                return False
            return True

    def tap_key(
        self,
        key: str,
        hold_sec: float = 0.05,
        abort_event: Optional[threading.Event] = None,
    ) -> None:
        norm = normalize_key_name(key)
        if not self.key_down(norm):
            return
        try:
            self._wait_hold(hold_sec, abort_event=abort_event)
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
                sent = self._dispatch(self._build_input(k, key_up=True))
                if sent <= 0:
                    self._record_dispatch_failure('release_all', k, allow_raise=False)
            return keys


class XInputUnavailableError(RuntimeError):
    """未安装 vgamepad 或 ViGEmBus 驱动不可用时抛出。"""


class XInputGamepadDriver:
    """可选虚拟 Xbox 360 手柄驱动（基于 vgamepad / ViGEmBus），同时兼容键盘移动与鼠标转向接口。"""

    def __init__(
        self,
        gamepad_obj: Optional[Any] = None,
        register_atexit: bool = False,
        sleep_fn: Callable[[float], None] = time.sleep,
        abort_event: Optional[threading.Event] = None,
    ) -> None:
        self._tracker = KeyStateTracker()
        self._lock = threading.RLock()
        self._sleep = sleep_fn
        self._abort_event: Optional[threading.Event] = abort_event
        self._right_stick_active: bool = False
        self._available = False
        self._unavailable_reason = ''
        self._pad = gamepad_obj
        if self._pad is not None:
            self._available = True
        else:
            try:
                import vgamepad as vg  # type: ignore[import-not-found]
                self._pad = vg.VX360Gamepad()
                self._available = True
            except Exception as exc:
                self._available = False
                self._unavailable_reason = f'vgamepad/ViGEmBus 不可用（可安装 vgamepad + ViGEmBus）: {exc}'
        if register_atexit:
            _register_weak_release(self)

    def set_abort_event(self, event: Optional[threading.Event]) -> None:
        self._abort_event = event

    def _wait_hold(self, hold_sec: float, abort_event: Optional[threading.Event] = None) -> None:
        sec = float(hold_sec)
        if sec <= 0.0:
            return
        ev = abort_event or self._abort_event
        if ev is not None:
            if self._sleep is time.sleep:
                ev.wait(sec)
                return
            if ev.is_set():
                return
        self._sleep(sec)

    @property
    def is_available(self) -> bool:
        return self._available

    @property
    def unavailable_reason(self) -> str:
        return self._unavailable_reason

    @property
    def tracker(self) -> KeyStateTracker:
        return self._tracker

    @property
    def pressed_keys(self) -> Set[str]:
        return self._tracker.pressed_keys

    def _sync_left_stick(self) -> None:
        if not self._available or self._pad is None:
            return
        pressed = self._tracker.pressed_keys
        lx = (1.0 if 'D' in pressed else 0.0) - (1.0 if 'A' in pressed else 0.0)
        ly = (1.0 if 'W' in pressed else 0.0) - (1.0 if 'S' in pressed else 0.0)
        self._pad.left_joystick_float(x_value_float=lx, y_value_float=ly)
        self._pad.update()

    def key_down(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_down(norm):
                return False
            if self._available and self._pad is not None:
                btn = XINPUT_BUTTON_MAP.get(norm)
                if btn is not None:
                    self._pad.press_button(btn)
                    self._pad.update()
                else:
                    self._sync_left_stick()
            return True

    def key_up(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_up(norm):
                return False
            if self._available and self._pad is not None:
                btn = XINPUT_BUTTON_MAP.get(norm)
                if btn is not None:
                    self._pad.release_button(btn)
                    self._pad.update()
                else:
                    self._sync_left_stick()
            return True

    def tap_key(
        self,
        key: str,
        hold_sec: float = 0.05,
        abort_event: Optional[threading.Event] = None,
    ) -> None:
        norm = normalize_key_name(key)
        if not self.key_down(norm):
            return
        try:
            self._wait_hold(hold_sec, abort_event=abort_event)
        finally:
            self.key_up(norm)

    def set_movement_keys(self, desired_keys: Iterable[str]) -> Tuple[List[str], List[str]]:
        desired_norm = {normalize_key_name(k) for k in desired_keys}
        with self._lock:
            current_move = self._tracker.pressed_keys & MOVEMENT_KEYS
            to_release = sorted(current_move - desired_norm)
            to_press = sorted(desired_norm - current_move)
            for k in to_release:
                self._tracker.mark_up(k)
                btn = XINPUT_BUTTON_MAP.get(k)
                if btn is not None and self._available and self._pad is not None:
                    self._pad.release_button(btn)
            for k in to_press:
                self._tracker.mark_down(k)
                btn = XINPUT_BUTTON_MAP.get(k)
                if btn is not None and self._available and self._pad is not None:
                    self._pad.press_button(btn)
            self._sync_left_stick()
            return to_release, to_press

    def stop_turn(self) -> None:
        """当视角偏航增量为 0 时将右摇杆回中，防止相机持续自旋。"""
        with self._lock:
            if not self._available or self._pad is None:
                self._right_stick_active = False
                return
            if self._right_stick_active:
                self._pad.right_joystick_float(x_value_float=0.0, y_value_float=0.0)
                self._pad.update()
                self._right_stick_active = False

    def turn_yaw_deg(self, yaw_delta_deg: float, **_kwargs: Any) -> int:
        with self._lock:
            if not self._available or self._pad is None:
                return 0
            val = float(yaw_delta_deg)
            if abs(val) <= 1e-4:
                self.stop_turn()
                return 0
            rx = max(-1.0, min(1.0, val / 45.0))
            self._pad.right_joystick_float(x_value_float=rx, y_value_float=0.0)
            self._pad.update()
            self._right_stick_active = True
            return int(round(rx * 100))

    def move_relative(self, dx: int, dy: int = 0) -> int:
        with self._lock:
            if not self._available or self._pad is None:
                return 0
            rx = max(-1.0, min(1.0, float(dx) / 180.0))
            ry = max(-1.0, min(1.0, -float(dy) / 180.0))
            self._pad.right_joystick_float(x_value_float=rx, y_value_float=ry)
            self._pad.update()
            self._right_stick_active = (abs(rx) > 1e-6 or abs(ry) > 1e-6)
            return 1

    def release_all(self) -> List[str]:
        with self._lock:
            keys = self._tracker.pop_all()
            self._right_stick_active = False
            if self._available and self._pad is not None:
                self._pad.reset()
                self._pad.update()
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

        # 自动将急停事件绑定到弱引用 release_all，并透传 estop_event 以支持可中断按键等待
        kb_ref = weakref.ref(keyboard)

        def _release_on_estop(_reason: str) -> None:
            kb_inst = kb_ref()
            if kb_inst is not None:
                kb_inst.release_all()

        self._estop_release_cb = _release_on_estop
        if hasattr(safety_guard, 'add_on_estop'):
            safety_guard.add_on_estop(self._estop_release_cb)
        estop_ev = getattr(safety_guard, 'estop_event', None)
        if hasattr(keyboard, 'set_abort_event') and isinstance(estop_ev, threading.Event):
            keyboard.set_abort_event(estop_ev)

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
        if self._safety_guard.is_stopped or self._safety_guard.poll_once() is True:
            self._keyboard.release_all()
            return False, f'estop:{self._safety_guard.stop_reason or "stopped"}'
        if not is_foreground or not self._safety_guard.is_action_allowed(is_foreground):
            self._keyboard.release_all()
            if self._safety_guard.is_stopped:
                return False, f'estop:{self._safety_guard.stop_reason or "stopped"}'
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

        if self._mouse is not None:
            if abs(float(cmd.yaw_delta_deg)) > 1e-4:
                self._mouse.turn_yaw_deg(float(cmd.yaw_delta_deg))
            elif hasattr(self._mouse, 'stop_turn'):
                self._mouse.stop_turn()

        if cmd.jump:
            self._keyboard.tap_key('SPACE', hold_sec=0.04)

        if cmd.interact_key:
            self._keyboard.tap_key(cmd.interact_key, hold_sec=0.05)

        return True, 'executed'
