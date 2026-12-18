"""独立 Windows 画面捕获抽象与零 GDI 泄漏 BitBlt 后端（零 OK-script 依赖）。

硬性安全与质量约束：
1. GDI 资源零泄漏：GetWindowDC / CreateCompatibleDC / CreateCompatibleBitmap / SelectObject
   必须在严格的 try...finally 中与 ReleaseDC / DeleteDC / DeleteObject / 恢复原对象配对释放。
2. 无效帧拦截：窗口最小化、尺寸为 0、BitBlt 失败或检测到全黑帧时明确抛出 CaptureError，
   严禁输出全黑图像误导下游视觉定位模块。
3. 自动输出 raw_bgr（原始客户区 BGR）与 norm_bgr（960×540 归一化 BGR）封装为 FramePacket。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
import ctypes
from dataclasses import dataclass
import time
from typing import Any, Callable, Optional, Tuple

import cv2
import numpy as np

from core.contracts import NORM_HEIGHT, NORM_WIDTH, FramePacket
from core.input_ctrl.window import GameWindowLocator, WindowInfo, WindowNotFoundError

SRCCOPY: int = 0x00CC0020
BI_RGB: int = 0
DIB_RGB_COLORS: int = 0


class CaptureError(RuntimeError):
    """画面捕获失败异常（窗口不可用 / GDI 调用失败 / 全黑无效帧）。"""

    def __init__(self, reason: str, message: str = '') -> None:
        self.reason = reason
        super().__init__(message or f'画面捕获失败: {reason}')


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', ctypes.c_uint32),
        ('biWidth', ctypes.c_int32),
        ('biHeight', ctypes.c_int32),
        ('biPlanes', ctypes.c_uint16),
        ('biBitCount', ctypes.c_uint16),
        ('biCompression', ctypes.c_uint32),
        ('biSizeImage', ctypes.c_uint32),
        ('biXPelsPerMeter', ctypes.c_int32),
        ('biYPelsPerMeter', ctypes.c_int32),
        ('biClrUsed', ctypes.c_uint32),
        ('biClrImportant', ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ('bmiHeader', _BITMAPINFOHEADER),
        ('bmiColors', ctypes.c_uint32 * 3),
    ]


@dataclass
class Win32GdiApi:
    """可注入/可 Mock 的纯 Win32 GDI 函数表，便于严格审计句柄配对释放。"""

    get_window_dc: Callable[[int], int]
    create_compatible_dc: Callable[[int], int]
    create_compatible_bitmap: Callable[[int, int, int], int]
    select_object: Callable[[int, int], int]
    bit_blt: Callable[[int, int, int, int, int, int, int, int, int], int]
    get_di_bits: Callable[[int, int, int, int, Any, Any, int], int]
    delete_object: Callable[[int], int]
    delete_dc: Callable[[int], int]
    release_dc: Callable[[int, int], int]

    @classmethod
    def system_default(cls) -> 'Win32GdiApi':
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        return cls(
            get_window_dc=user32.GetWindowDC,
            create_compatible_dc=gdi32.CreateCompatibleDC,
            create_compatible_bitmap=gdi32.CreateCompatibleBitmap,
            select_object=gdi32.SelectObject,
            bit_blt=gdi32.BitBlt,
            get_di_bits=gdi32.GetDIBits,
            delete_object=gdi32.DeleteObject,
            delete_dc=gdi32.DeleteDC,
            release_dc=user32.ReleaseDC,
        )


class CaptureBackend(ABC):
    """画面捕获后端抽象基类（支持后续扩展 WGC 等后端而不影响下游 Vision）。"""

    @abstractmethod
    def capture(self, window_info: Optional[WindowInfo] = None) -> FramePacket:
        """抓取一帧有效游戏画面并返回 FramePacket；失败时抛出 CaptureError。"""

    def close(self) -> None:
        """释放后端长期持有的资源（如有）。"""

    def __enter__(self) -> 'CaptureBackend':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class Win32BitBltCapture(CaptureBackend):
    """基于纯 Win32 BitBlt 的零泄漏客户区画面捕获后端。"""

    def __init__(
        self,
        locator: Optional[GameWindowLocator] = None,
        gdi: Optional[Win32GdiApi] = None,
        norm_size: Tuple[int, int] = (NORM_WIDTH, NORM_HEIGHT),
        black_mean_threshold: float = 1.5,
        black_std_threshold: float = 1.0,
        require_foreground: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.locator = locator or GameWindowLocator()
        self.gdi = gdi or Win32GdiApi.system_default()
        self.norm_size = (int(norm_size[0]), int(norm_size[1]))
        self.black_mean_threshold = float(black_mean_threshold)
        self.black_std_threshold = float(black_std_threshold)
        self.require_foreground = bool(require_foreground)
        self._clock = clock
        self._frame_seq: int = 0

    def _validate_window(self, info: WindowInfo) -> None:
        if info.is_minimized or not info.is_visible:
            raise CaptureError('window_minimized', f'游戏窗口不可见或已最小化 (hwnd={info.hwnd})')
        if info.width <= 0 or info.height <= 0:
            raise CaptureError('empty_client_rect', f'游戏窗口客户区尺寸无效: {info.width}x{info.height}')
        if self.require_foreground and not info.is_foreground:
            raise CaptureError('window_not_foreground', f'游戏窗口不在前台 (hwnd={info.hwnd})')

    def _validate_frame(self, bgr: np.ndarray) -> None:
        if bgr is None or bgr.size == 0 or bgr.ndim != 3 or bgr.shape[2] != 3:
            raise CaptureError('invalid_frame_shape', '抓帧结果维度无效')
        # 使用 4× 步长零拷贝视图检验全黑帧，避免对 1080p 6.2M 元素全量求均值/标准差
        sample = bgr[::4, ::4] if (bgr.shape[0] >= 16 and bgr.shape[1] >= 16) else bgr
        mean_val = float(sample.mean())
        if mean_val < self.black_mean_threshold:
            std_val = float(sample.std())
            if std_val < self.black_std_threshold:
                raise CaptureError(
                    'black_frame',
                    f'检测到全黑无效帧 (mean={mean_val:.3f}, std={std_val:.3f})',
                )

    def _grab_client_bgr(self, client_rect: Tuple[int, int, int, int], width: int, height: int) -> np.ndarray:
        """从桌面 DC 按客户区屏幕矩形执行 BitBlt，严格保证全部 GDI 句柄配对释放。"""
        left, top, _right, _bottom = client_rect
        dc_hwnd = 0  # 桌面 DC，配合客户区屏幕坐标精准截取前台客户区（无标题栏偏移）
        src_dc = 0
        mem_dc = 0
        bitmap = 0
        old_obj = 0
        try:
            src_dc = self.gdi.get_window_dc(dc_hwnd)
            if not src_dc:
                raise CaptureError('get_window_dc_failed', 'GetWindowDC 返回空句柄')

            mem_dc = self.gdi.create_compatible_dc(src_dc)
            if not mem_dc:
                raise CaptureError('create_compatible_dc_failed', 'CreateCompatibleDC 返回空句柄')

            bitmap = self.gdi.create_compatible_bitmap(src_dc, width, height)
            if not bitmap:
                raise CaptureError('create_compatible_bitmap_failed', 'CreateCompatibleBitmap 返回空句柄')

            old_obj = self.gdi.select_object(mem_dc, bitmap)
            if not old_obj:
                raise CaptureError('select_object_failed', 'SelectObject 返回空句柄')

            ok = self.gdi.bit_blt(mem_dc, 0, 0, width, height, src_dc, left, top, SRCCOPY)
            if not ok:
                raise CaptureError('bitblt_failed', 'Win32 BitBlt 返回失败')

            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height  # top-down DIB，无需上下翻转
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB

            buf = np.empty((height, width, 4), dtype=np.uint8)
            scanlines = self.gdi.get_di_bits(
                mem_dc,
                bitmap,
                0,
                height,
                buf.ctypes.data_as(ctypes.c_void_p),
                ctypes.byref(bmi),
                DIB_RGB_COLORS,
            )
            if not scanlines:
                raise CaptureError('get_dibits_failed', 'Win32 GetDIBits 返回 0 扫描行')

            return np.ascontiguousarray(buf[:, :, :3])
        finally:
            if mem_dc and old_obj:
                try:
                    self.gdi.select_object(mem_dc, old_obj)
                except Exception:
                    pass
            if bitmap:
                try:
                    self.gdi.delete_object(bitmap)
                except Exception:
                    pass
            if mem_dc:
                try:
                    self.gdi.delete_dc(mem_dc)
                except Exception:
                    pass
            if src_dc:
                try:
                    self.gdi.release_dc(dc_hwnd, src_dc)
                except Exception:
                    pass

    def capture(self, window_info: Optional[WindowInfo] = None) -> FramePacket:
        """定位当前游戏窗口（或复用已传入的 WindowInfo）、抓取客户区 BGR 帧并生成归一化帧。"""
        t0 = float(self._clock())
        if window_info is not None:
            info = window_info
        else:
            try:
                info = self.locator.locate(require_visible=True, allow_minimized=True)
            except WindowNotFoundError as exc:
                raise CaptureError('window_not_found', str(exc)) from exc

        self._validate_window(info)
        raw_bgr = self._grab_client_bgr(info.client_rect, info.width, info.height)
        self._validate_frame(raw_bgr)

        if (info.width, info.height) == self.norm_size:
            norm_bgr = raw_bgr.copy()
        else:
            norm_bgr = cv2.resize(raw_bgr, self.norm_size, interpolation=cv2.INTER_AREA)

        t1 = float(self._clock())
        self._frame_seq += 1
        return FramePacket(
            frame_id=self._frame_seq,
            timestamp_monotonic=t1,
            raw_bgr=raw_bgr,
            norm_bgr=norm_bgr,
            raw_size=(info.width, info.height),
            client_rect=info.client_rect,
            is_foreground=info.is_foreground,
            window_title=info.title,
            capture_ms=round((t1 - t0) * 1000.0, 3),
            backend='win32_bitblt',
        )
