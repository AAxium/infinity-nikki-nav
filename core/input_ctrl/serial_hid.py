"""标准串口 USB HID 硬件键鼠模拟器驱动接口（零 ok / pynput / PySide6 依赖）。

供外接 RP2040 / Arduino Leonardo / CH9329 等物理 USB HID 设备使用：
  - 文本协议（ASCII 行协议，默认 115200 bps）：
      * KD:<KEY>\\n        按下按键（例如 KD:W）
      * KU:<KEY>\\n        释放按键（例如 KU:W）
      * MM:<dx>,<dy>\\n    相对鼠标位移（例如 MM:24,0）
      * MD:<L|R>\\n        鼠标按键按下
      * MU:<L|R>\\n        鼠标按键释放
      * RA\\n              物理全键释放（急停/退出保底）
  - 支持注入自定义 writer（便于纯离线单元测试，无需真实串口或 pyserial）。
"""
from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import threading
import time
from typing import Callable, Iterable, List, Optional, Set, Tuple

from core.input_ctrl.keyboard import (
    MOVEMENT_KEYS,
    VIRTUAL_KEY_CODES,
    WM_KEYDOWN,
    WM_KEYUP,
    KeyStateTracker,
    build_hwnd_key_lparam,
    normalize_key_name,
)

SerialWriteFn = Callable[[bytes], int]


class SerialHIDNotAvailableError(RuntimeError):
    """未安装 pyserial 或指定串口不可用时抛出。"""


class SerialHIDTransport:
    """轻量串口写入封装，兼容 pyserial 或内存 Mock 传输层。"""

    def __init__(
        self,
        port: str = 'COM3',
        baudrate: int = 115200,
        timeout: float = 0.2,
        write_fn: Optional[SerialWriteFn] = None,
    ) -> None:
        self.port = str(port)
        self.baudrate = int(baudrate)
        self.timeout = float(timeout)
        self._write_fn: Optional[SerialWriteFn] = write_fn
        self._serial_obj = None

    def open(self) -> None:
        if self._write_fn is not None or self._serial_obj is not None:
            return
        try:
            import serial  # type: ignore[import-not-found]
        except ImportError as exc:
            raise SerialHIDNotAvailableError(
                '未安装 pyserial，无法打开串口 USB HID 设备（可执行 pip install pyserial 后重试）。'
            ) from exc
        try:
            self._serial_obj = serial.Serial(self.port, baudrate=self.baudrate, timeout=self.timeout)
        except Exception as exc:
            raise SerialHIDNotAvailableError(f'无法打开串口 {self.port}: {exc}') from exc

    def send_line(self, line: str) -> int:
        payload = (line.rstrip('\r\n') + '\n').encode('ascii')
        if self._write_fn is not None:
            res = self._write_fn(payload)
            return len(payload) if res is None else int(res)
        if self._serial_obj is None:
            self.open()
        assert self._serial_obj is not None
        return int(self._serial_obj.write(payload))

    def close(self) -> None:
        if self._serial_obj is not None:
            try:
                self._serial_obj.close()
            except Exception:
                pass
            self._serial_obj = None


class SerialHIDKeyboardDriver:
    """基于串口 USB HID 的防粘滞键盘驱动（与 Win32KeyboardDriver 同接口契约）。"""

    def __init__(
        self,
        transport: Optional[SerialHIDTransport] = None,
        *,
        port: str = 'COM3',
        baudrate: int = 115200,
        write_fn: Optional[SerialWriteFn] = None,
        register_atexit: bool = False,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._transport = transport or SerialHIDTransport(port=port, baudrate=baudrate, write_fn=write_fn)
        self._tracker = KeyStateTracker()
        self._sleep = sleep_fn
        if register_atexit:
            atexit.register(self.release_all)

    def set_movement_keys(self, desired_keys: Iterable[str]) -> Tuple[List[str], List[str]]:
        desired_norm = {normalize_key_name(k) for k in desired_keys}
        current_move = self._tracker.pressed_keys & MOVEMENT_KEYS
        to_release = sorted(current_move - desired_norm)
        to_press = sorted(desired_norm - current_move)
        for k in to_release:
            self.key_up(k)
        for k in to_press:
            self.key_down(k)
        return to_release, to_press

    @property
    def tracker(self) -> KeyStateTracker:
        return self._tracker

    def key_down(self, key: str) -> bool:
        norm = normalize_key_name(key)
        if not self._tracker.mark_down(norm):
            return False
        self._transport.send_line(f'KD:{norm}')
        return True

    def key_up(self, key: str) -> bool:
        norm = normalize_key_name(key)
        if not self._tracker.mark_up(norm):
            return False
        self._transport.send_line(f'KU:{norm}')
        return True

    def tap_key(self, key: str, hold_sec: float = 0.05) -> None:
        _ = hold_sec
        norm = normalize_key_name(key)
        self.key_down(norm)
        self.key_up(norm)

    def release_all(self) -> int:
        keys = self._tracker.pop_all()
        for k in keys:
            self._transport.send_line(f'KU:{k}')
        self._transport.send_line('RA')
        return len(keys)

    def close(self) -> None:
        try:
            self.release_all()
        finally:
            self._transport.close()


class SerialHIDMouseDriver:
    """基于串口 USB HID 的相对视角转向与点击驱动（与 Win32MouseDriver 同接口契约）。"""

    def __init__(
        self,
        transport: Optional[SerialHIDTransport] = None,
        *,
        port: str = 'COM3',
        baudrate: int = 115200,
        pixels_per_deg: float = 6.5,
        max_step_pixels: int = 180,
        write_fn: Optional[SerialWriteFn] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._transport = transport or SerialHIDTransport(port=port, baudrate=baudrate, write_fn=write_fn)
        self._pixels_per_deg = float(pixels_per_deg)
        self._max_step_pixels = int(max_step_pixels)
        self._sleep = sleep_fn

    def move_relative(self, dx: int, dy: int = 0) -> int:
        ix, iy = int(dx), int(dy)
        if ix == 0 and iy == 0:
            return 0
        return self._transport.send_line(f'MM:{ix},{iy}')

    def turn_yaw_deg(
        self,
        yaw_delta_deg: float,
        pixels_per_deg: Optional[float] = None,
        max_step_pixels: Optional[int] = None,
    ) -> int:
        ppd = self._pixels_per_deg if pixels_per_deg is None else float(pixels_per_deg)
        limit = self._max_step_pixels if max_step_pixels is None else int(max_step_pixels)
        raw_dx = int(round(float(yaw_delta_deg) * ppd))
        clamped_dx = max(-limit, min(limit, raw_dx))
        if clamped_dx != 0:
            self.move_relative(clamped_dx, 0)
        return clamped_dx

    def mouse_down(self, button: str = 'left') -> int:
        tag = 'R' if str(button).strip().lower() == 'right' else 'L'
        return self._transport.send_line(f'MD:{tag}')

    def mouse_up(self, button: str = 'left') -> int:
        tag = 'R' if str(button).strip().lower() == 'right' else 'L'
        return self._transport.send_line(f'MU:{tag}')

    def close(self) -> None:
        self._transport.close()


PostMsgFn = Callable[[int, int, int, int], int]


def default_post_message(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    fn = ctypes.windll.user32.PostMessageW
    fn.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    fn.restype = wintypes.BOOL
    return int(fn(int(hwnd), int(msg), int(wparam), int(lparam)))


class HwndMessageKeyboardDriver:
    """向目标窗口/UE5 子视口 HWND 投递带硬件扫描码掩码的 WM_KEYDOWN/WM_KEYUP 键盘驱动。"""

    def __init__(
        self,
        hwnd: int = 0,
        *,
        post_message_fn: Optional[PostMsgFn] = None,
        register_atexit: bool = False,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._hwnd = int(hwnd)
        self._post_msg: PostMsgFn = post_message_fn or default_post_message
        self._tracker = KeyStateTracker()
        self._sleep = sleep_fn
        self._lock = threading.RLock()
        if register_atexit:
            atexit.register(self.release_all)

    @property
    def hwnd(self) -> int:
        return self._hwnd

    def set_hwnd(self, hwnd: int) -> None:
        self._hwnd = int(hwnd)

    @property
    def tracker(self) -> KeyStateTracker:
        return self._tracker

    @property
    def pressed_keys(self) -> Set[str]:
        return self._tracker.pressed_keys

    def key_down(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_down(norm):
                return False
            if self._hwnd:
                self._post_msg(
                    self._hwnd,
                    WM_KEYDOWN,
                    VIRTUAL_KEY_CODES[norm],
                    build_hwnd_key_lparam(norm, key_up=False),
                )
            return True

    def key_up(self, key: str) -> bool:
        norm = normalize_key_name(key)
        with self._lock:
            if not self._tracker.mark_up(norm):
                return False
            if self._hwnd:
                self._post_msg(
                    self._hwnd,
                    WM_KEYUP,
                    VIRTUAL_KEY_CODES[norm],
                    build_hwnd_key_lparam(norm, key_up=True),
                )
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
        with self._lock:
            keys = self._tracker.pop_all()
            if self._hwnd:
                for k in keys:
                    self._post_msg(
                        self._hwnd,
                        WM_KEYUP,
                        VIRTUAL_KEY_CODES[k],
                        build_hwnd_key_lparam(k, key_up=True),
                    )
            return keys
