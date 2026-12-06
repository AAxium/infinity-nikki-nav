"""独立 Windows 窗口定位与画面捕获子系统（零 OK-script、零 pynput 依赖）。"""
from core.input_ctrl.capture import (
    CaptureBackend,
    CaptureError,
    Win32BitBltCapture,
    Win32GdiApi,
)
from core.input_ctrl.window import (
    DEFAULT_EXE_NAMES,
    DEFAULT_TITLE_PATTERN,
    DEFAULT_WINDOW_CLASS,
    GameWindowLocator,
    WindowInfo,
    WindowNotFoundError,
    enable_dpi_awareness,
)

__all__ = [
    'DEFAULT_EXE_NAMES',
    'DEFAULT_WINDOW_CLASS',
    'DEFAULT_TITLE_PATTERN',
    'WindowInfo',
    'WindowNotFoundError',
    'GameWindowLocator',
    'enable_dpi_awareness',
    'CaptureError',
    'CaptureBackend',
    'Win32GdiApi',
    'Win32BitBltCapture',
]
