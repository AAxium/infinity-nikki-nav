"""Windows 原生 SendInput 鼠标视角转向与客户区归一化点击驱动（零 ok / pynput 依赖）。"""
from __future__ import annotations

import ctypes
import sys
import time
from typing import Callable, Optional, Tuple

from core.contracts import NORM_HEIGHT, NORM_WIDTH
from core.input_ctrl.keyboard import (
    ERROR_ACCESS_DENIED,
    INPUT,
    INPUT_MOUSE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEINPUT,
    SendInputFn,
    UIPIAccessDeniedError,
    _default_last_error,
    default_send_input,
)


def default_virtual_screen_metrics() -> Tuple[int, int, int, int]:
    """查询 Windows 虚拟桌面几何 (vx, vy, vw, vh) 用于绝对坐标归一化。"""
    try:
        u32 = ctypes.windll.user32
        vx = int(u32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(u32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = int(u32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
        vh = int(u32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        if vw > 0 and vh > 0:
            return vx, vy, vw, vh
    except Exception:
        pass
    return 0, 0, 1920, 1080


class Win32MouseDriver:
    """基于 Win32 SendInput 的平滑视角转向与归一化点击驱动。"""

    def __init__(
        self,
        send_input_fn: Optional[SendInputFn] = None,
        pixels_per_deg: float = 6.5,
        max_step_pixels: int = 180,
        virtual_screen_fn: Optional[Callable[[], Tuple[int, int, int, int]]] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        last_error_fn: Optional[Callable[[], int]] = None,
        raise_on_uipi: bool = False,
    ) -> None:
        if float(pixels_per_deg) <= 0.0:
            raise ValueError(f'pixels_per_deg 必须大于 0: {pixels_per_deg}')
        if int(max_step_pixels) <= 0:
            raise ValueError(f'max_step_pixels 必须大于 0: {max_step_pixels}')
        self._send_input: SendInputFn = send_input_fn or default_send_input
        self._pixels_per_deg: float = float(pixels_per_deg)
        self._max_step_pixels: int = int(max_step_pixels)
        self._virtual_screen_fn = virtual_screen_fn or default_virtual_screen_metrics
        self._sleep = sleep_fn
        self._last_error_fn: Callable[[], int] = last_error_fn or _default_last_error
        self._raise_on_uipi: bool = bool(raise_on_uipi)
        self._failed_dispatch_count: int = 0
        self._uipi_error_count: int = 0
        self._uipi_blocked: bool = False
        self._last_dispatch_error: Optional[str] = None

    @property
    def pixels_per_deg(self) -> float:
        return self._pixels_per_deg

    @property
    def max_step_pixels(self) -> int:
        return self._max_step_pixels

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

    def _record_dispatch_failure(self, flags: int) -> None:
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
                f'Win32 鼠标 SendInput 被 UIPI 拦截 (ERROR_ACCESS_DENIED=5, flags={flags})：'
                '请使用管理员权限运行脚本。'
            )
            self._last_dispatch_error = msg
            if first_uipi:
                print(f'[UIPI警告] {msg}', file=sys.stderr)
            if self._raise_on_uipi:
                raise UIPIAccessDeniedError(msg)
        else:
            self._last_dispatch_error = f'Win32 鼠标 SendInput 返回 0 (last_error={err_code}, flags={flags})'

    def _dispatch(self, mi: MOUSEINPUT) -> int:
        inp = INPUT(type=INPUT_MOUSE, mi=mi)
        arr = (INPUT * 1)(inp)
        sent = int(self._send_input(1, ctypes.byref(arr), ctypes.sizeof(INPUT)))
        if sent <= 0:
            self._record_dispatch_failure(int(mi.dwFlags))
        return sent

    def move_relative(self, dx: int, dy: int = 0) -> int:
        """发送相对鼠标位移（用于第三人称相机平滑转向）。"""
        ix, iy = int(dx), int(dy)
        if ix == 0 and iy == 0:
            return 0
        return self._dispatch(
            MOUSEINPUT(dx=ix, dy=iy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0)
        )

    def turn_yaw_deg(
        self,
        yaw_delta_deg: float,
        pixels_per_deg: Optional[float] = None,
        max_step_pixels: Optional[int] = None,
    ) -> int:
        """按标定灵敏度将视角偏航角度增量转换为限幅相对像素位移并发送，返回实际发送 dx。"""
        ppd = self._pixels_per_deg if pixels_per_deg is None else float(pixels_per_deg)
        limit = self._max_step_pixels if max_step_pixels is None else int(max_step_pixels)
        raw_dx = int(round(float(yaw_delta_deg) * ppd))
        clamped_dx = max(-limit, min(limit, raw_dx))
        if clamped_dx != 0:
            if self.move_relative(clamped_dx, 0) <= 0:
                return 0
        return clamped_dx

    @staticmethod
    def norm_to_screen(
        norm_x: float,
        norm_y: float,
        client_rect: Tuple[int, int, int, int],
        ref_size: Tuple[int, int] = (NORM_WIDTH, NORM_HEIGHT),
    ) -> Tuple[int, int]:
        """将参考归一化坐标（默认 960x540，支持任意等比画幅 ref_size）精确映射至游戏客户区物理屏幕坐标。"""
        left, top, right, bottom = (int(v) for v in client_rect)
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            raise ValueError(f'无效客户区矩形: {client_rect}')
        ref_w = max(1.0, float(ref_size[0]))
        ref_h = max(1.0, float(ref_size[1]))
        nx = max(0.0, min(ref_w, float(norm_x)))
        ny = max(0.0, min(ref_h, float(norm_y)))
        sx = left + int(round((nx / ref_w) * width))
        sy = top + int(round((ny / ref_h) * height))
        return sx, sy

    def move_absolute_screen(self, screen_x: int, screen_y: int) -> Tuple[int, int]:
        """移动鼠标至绝对屏幕坐标（经虚拟桌面 0..65535 归一化）。"""
        vx, vy, vw, vh = self._virtual_screen_fn()
        abs_x = int(round(((int(screen_x) - vx) * 65535.0) / max(1, vw - 1)))
        abs_y = int(round(((int(screen_y) - vy) * 65535.0) / max(1, vh - 1)))
        abs_x = max(0, min(65535, abs_x))
        abs_y = max(0, min(65535, abs_y))
        sent = self._dispatch(
            MOUSEINPUT(
                dx=abs_x,
                dy=abs_y,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=0,
            )
        )
        if sent != 1:
            raise RuntimeError("SendInput failed to move cursor; check game and Python integrity levels")
        return abs_x, abs_y

    def mouse_down(self, button: str = 'left') -> int:
        """发送鼠标按键按下事件（仅使用 Win32 SendInput）。"""
        btn = str(button).strip().lower()
        flag = MOUSEEVENTF_RIGHTDOWN if btn == 'right' else MOUSEEVENTF_LEFTDOWN
        return self._dispatch(MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flag, time=0, dwExtraInfo=0))

    def mouse_up(self, button: str = 'left') -> int:
        """发送鼠标按键松开事件（仅使用 Win32 SendInput）。"""
        btn = str(button).strip().lower()
        flag = MOUSEEVENTF_RIGHTUP if btn == 'right' else MOUSEEVENTF_LEFTUP
        return self._dispatch(MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flag, time=0, dwExtraInfo=0))

    def drag_norm(
        self,
        start_norm: Tuple[float, float],
        end_norm: Tuple[float, float],
        client_rect: Tuple[int, int, int, int],
        *,
        button: str = 'left',
        steps: int = 16,
        step_delay_sec: float = 0.015,
        ref_size: Tuple[int, int] = (NORM_WIDTH, NORM_HEIGHT),
        abort_check: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """在客户区归一化坐标系内执行平滑插值鼠标拖拽；任意中断均保证松开按键零粘滞。

        返回 True 表示完整完成拖拽，False 表示中途被 abort_check 拦截并安全松开按键。
        """
        sx0, sy0 = self.norm_to_screen(start_norm[0], start_norm[1], client_rect, ref_size=ref_size)
        sx1, sy1 = self.norm_to_screen(end_norm[0], end_norm[1], client_rect, ref_size=ref_size)
        n_steps = max(2, int(steps))
        delay = max(0.0, float(step_delay_sec))

        if abort_check is not None and abort_check():
            return False

        self.move_absolute_screen(sx0, sy0)
        if delay > 0.0:
            self._sleep(delay)
        self.mouse_down(button=button)
        completed = True
        try:
            for i in range(1, n_steps + 1):
                if abort_check is not None and abort_check():
                    completed = False
                    break
                t = i / float(n_steps)
                cx = int(round(sx0 + (sx1 - sx0) * t))
                cy = int(round(sy0 + (sy1 - sy0) * t))
                self.move_absolute_screen(cx, cy)
                if delay > 0.0:
                    self._sleep(delay)
        finally:
            self.mouse_up(button=button)
        return completed

    def click_at_norm(
        self,
        norm_x: float,
        norm_y: float,
        client_rect: Tuple[int, int, int, int],
        button: str = 'left',
        hold_sec: float = 0.03,
        ref_size: Tuple[int, int] = (NORM_WIDTH, NORM_HEIGHT),
    ) -> Tuple[int, int]:
        """将参考归一化坐标（默认 960x540，支持任意画幅 ref_size）映射至游戏客户区并执行点击。"""
        sx, sy = self.norm_to_screen(norm_x, norm_y, client_rect, ref_size=ref_size)
        self.move_absolute_screen(sx, sy)
        self.mouse_down(button=button)
        if hold_sec > 0.0:
            self._sleep(float(hold_sec))
        self.mouse_up(button=button)
        return sx, sy
