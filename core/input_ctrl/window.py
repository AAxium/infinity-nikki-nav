"""纯 Win32 游戏窗口定位与客户区坐标换算（只读，严禁 MoveWindow / ShowWindow）。

匹配规则沿用本仓库实机验证结果：
  - 进程名  : X6Game-Win64-Shipping.exe
  - 窗口类  : UnrealWindow
  - 标题    : 匹配 ^无限暖暖\\s*$ 或包含「暖暖」
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import re
import sys
from typing import List, Optional, Pattern, Sequence, Set, Tuple

import psutil

_PSUTIL_ACCESS_DENIED = psutil.AccessDenied
_PSUTIL_NO_SUCH = (psutil.NoSuchProcess, psutil.ZombieProcess)

if sys.platform == "win32":
    import win32gui
    import win32process
else:
    win32gui = win32process = None

DEFAULT_EXE_NAMES: Tuple[str, ...] = ('X6Game-Win64-Shipping.exe',)
DEFAULT_WINDOW_CLASS: str = 'UnrealWindow'
DEFAULT_TITLE_PATTERN: Pattern[str] = re.compile(r'暖暖')

_dpi_initialized = False


def enable_dpi_awareness() -> bool:
    """启用 Per-Monitor DPI 感知，确保 GetClientRect/ClientToScreen/BitBlt 返回真实物理像素。"""
    global _dpi_initialized
    if _dpi_initialized:
        return True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        _dpi_initialized = True
        return True
    except Exception:
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        _dpi_initialized = True
        return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        _dpi_initialized = True
        return True
    except Exception:
        return False


class WindowNotFoundError(RuntimeError):
    """未找到符合条件的游戏窗口或窗口已最小化/不可见。"""


@dataclass(frozen=True)
class WindowInfo:
    """游戏窗口实时元信息（全物理像素坐标）。"""

    hwnd: int
    pid: int
    exe_name: str
    title: str
    class_name: str
    client_rect: Tuple[int, int, int, int]    # (left, top, right, bottom) 屏幕坐标
    width: int
    height: int
    is_visible: bool
    is_minimized: bool
    is_foreground: bool


class GameWindowLocator:
    """基于 win32gui + win32process + psutil 的只读游戏窗口定位器（支持缓存 hwnd 快速路径）。"""

    def __init__(
        self,
        exe_names: Sequence[str] = DEFAULT_EXE_NAMES,
        window_class: Optional[str] = DEFAULT_WINDOW_CLASS,
        title_pattern: Optional[Pattern[str]] = DEFAULT_TITLE_PATTERN,
        ensure_dpi_aware: bool = True,
    ) -> None:
        self.exe_names = tuple(name.lower() for name in exe_names)
        self.window_class = window_class
        self.title_pattern = title_pattern
        self._cached_hwnd: Optional[int] = None
        self._cached_pid: int = 0
        self._cached_exe_name: str = ''
        self._access_denied_count: int = 0
        self._access_denied_pids: Set[int] = set()
        self._last_access_denied_pid: Optional[int] = None
        self._enum_scan_count: int = 0
        self._cache_hit_count: int = 0
        if ensure_dpi_aware:
            enable_dpi_awareness()

    @property
    def cached_hwnd(self) -> Optional[int]:
        return self._cached_hwnd

    @property
    def access_denied_count(self) -> int:
        return self._access_denied_count

    @property
    def last_access_denied_pid(self) -> Optional[int]:
        return self._last_access_denied_pid

    @property
    def access_denied_pids(self) -> Tuple[int, ...]:
        return tuple(sorted(self._access_denied_pids))

    @property
    def enum_scan_count(self) -> int:
        return self._enum_scan_count

    @property
    def cache_hit_count(self) -> int:
        return self._cache_hit_count

    def invalidate_cache(self) -> None:
        """清除已缓存的游戏窗口句柄，下次 locate() 将重新执行 EnumWindows。"""
        self._cached_hwnd = None
        self._cached_pid = 0
        self._cached_exe_name = ''

    def _matches_process(self, hwnd: int) -> Optional[Tuple[int, str]]:
        pid = 0
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                return None
            proc_name = psutil.Process(pid).name()
            if proc_name.lower() in self.exe_names:
                return int(pid), str(proc_name)
        except _PSUTIL_ACCESS_DENIED:
            self._access_denied_count += 1
            if pid:
                self._last_access_denied_pid = int(pid)
                self._access_denied_pids.add(int(pid))
            return None
        except _PSUTIL_NO_SUCH:
            return None
        except Exception:
            return None
        return None

    def inspect_hwnd(
        self,
        hwnd: int,
        *,
        proc_info: Optional[Tuple[int, str]] = None,
        title: Optional[str] = None,
        class_name: Optional[str] = None,
        is_visible: Optional[bool] = None,
        is_minimized: Optional[bool] = None,
    ) -> WindowInfo:
        """读取指定窗口句柄的客户区屏幕坐标、可见性、最小化与前台状态（只读）。"""
        if win32gui is None:
            raise WindowNotFoundError("游戏窗口定位仅支持 Windows")
        resolved_title = (win32gui.GetWindowText(hwnd) or '') if title is None else str(title)
        resolved_class = (win32gui.GetClassName(hwnd) or '') if class_name is None else str(class_name)
        resolved_visible = bool(win32gui.IsWindowVisible(hwnd)) if is_visible is None else bool(is_visible)
        resolved_minimized = bool(win32gui.IsIconic(hwnd)) if is_minimized is None else bool(is_minimized)
        fg_hwnd = win32gui.GetForegroundWindow()
        is_foreground = bool(fg_hwnd and int(fg_hwnd) == int(hwnd))

        proc_match = proc_info if proc_info is not None else self._matches_process(hwnd)
        pid, exe_name = proc_match if proc_match is not None else (0, '')

        if resolved_minimized or not resolved_visible:
            client_rect = (0, 0, 0, 0)
            width, height = 0, 0
        else:
            c_left, c_top, c_right, c_bottom = win32gui.GetClientRect(hwnd)
            width = max(0, int(c_right - c_left))
            height = max(0, int(c_bottom - c_top))
            scr_left, scr_top = win32gui.ClientToScreen(hwnd, (int(c_left), int(c_top)))
            client_rect = (
                int(scr_left),
                int(scr_top),
                int(scr_left) + width,
                int(scr_top) + height,
            )

        return WindowInfo(
            hwnd=int(hwnd),
            pid=pid,
            exe_name=exe_name,
            title=resolved_title,
            class_name=resolved_class,
            client_rect=client_rect,
            width=width,
            height=height,
            is_visible=resolved_visible,
            is_minimized=resolved_minimized,
            is_foreground=is_foreground,
        )

    def _try_cached_locate(
        self,
        *,
        require_visible: bool,
        allow_minimized: bool,
    ) -> Optional[WindowInfo]:
        hwnd = self._cached_hwnd
        if not hwnd or win32gui is None:
            return None
        try:
            if not win32gui.IsWindow(hwnd):
                self.invalidate_cache()
                return None
            class_name = win32gui.GetClassName(hwnd) or ''
            if self.window_class and class_name != self.window_class:
                self.invalidate_cache()
                return None
            title = win32gui.GetWindowText(hwnd) or ''
            if self.title_pattern is not None and not self.title_pattern.search(title):
                self.invalidate_cache()
                return None
            _, cur_pid = win32process.GetWindowThreadProcessId(hwnd)
            if not cur_pid:
                self.invalidate_cache()
                return None
            if int(cur_pid) == self._cached_pid and self._cached_exe_name:
                proc_info: Optional[Tuple[int, str]] = (self._cached_pid, self._cached_exe_name)
            else:
                proc_info = self._matches_process(hwnd)
                if proc_info is None:
                    self.invalidate_cache()
                    return None
                self._cached_pid, self._cached_exe_name = proc_info

            is_visible = bool(win32gui.IsWindowVisible(hwnd))
            is_minimized = bool(win32gui.IsIconic(hwnd))
            if require_visible and not is_visible:
                return None
            if not allow_minimized and is_minimized:
                return None
            info = self.inspect_hwnd(
                hwnd,
                proc_info=proc_info,
                title=title,
                class_name=class_name,
                is_visible=is_visible,
                is_minimized=is_minimized,
            )
            if not allow_minimized and (info.width <= 0 or info.height <= 0):
                return None
            self._cache_hit_count += 1
            return info
        except Exception:
            self.invalidate_cache()
            return None

    def find_all(self, require_visible: bool = True, allow_minimized: bool = False) -> List[WindowInfo]:
        """枚举所有匹配进程名、窗口类与标题的游戏窗口（单次匹配仅查询一次进程名）。"""
        if win32gui is None:
            raise WindowNotFoundError("游戏窗口定位仅支持 Windows")
        self._enum_scan_count += 1
        found: List[WindowInfo] = []

        def _visit(hwnd: int, _extra) -> bool:
            try:
                is_visible = bool(win32gui.IsWindowVisible(hwnd))
                if require_visible and not is_visible:
                    return True
                is_minimized = bool(win32gui.IsIconic(hwnd))
                if not allow_minimized and is_minimized:
                    return True
                class_name = win32gui.GetClassName(hwnd) or ''
                if self.window_class and class_name != self.window_class:
                    return True
                title = win32gui.GetWindowText(hwnd) or ''
                if self.title_pattern is not None and not self.title_pattern.search(title):
                    return True
                proc_match = self._matches_process(hwnd)
                if proc_match is None:
                    return True
                info = self.inspect_hwnd(
                    hwnd,
                    proc_info=proc_match,
                    title=title,
                    class_name=class_name,
                    is_visible=is_visible,
                    is_minimized=is_minimized,
                )
                if not allow_minimized and (info.width <= 0 or info.height <= 0):
                    return True
                found.append(info)
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_visit, None)
        # 前台窗口优先，其次按客户区面积降序
        found.sort(key=lambda w: (w.is_foreground, w.width * w.height), reverse=True)
        return found

    def locate(
        self,
        require_visible: bool = True,
        allow_minimized: bool = False,
        *,
        use_cache: bool = True,
    ) -> WindowInfo:
        """定位主游戏窗口；优先复用已缓存 hwnd 快速路径，失效时回退 EnumWindows。"""
        if use_cache:
            cached = self._try_cached_locate(
                require_visible=require_visible,
                allow_minimized=allow_minimized,
            )
            if cached is not None:
                return cached

        matches = self.find_all(require_visible=require_visible, allow_minimized=allow_minimized)
        if not matches:
            self.invalidate_cache()
            denied_hint = (
                f', 权限受拒进程数={self._access_denied_count}'
                if self._access_denied_count > 0
                else ''
            )
            raise WindowNotFoundError(
                f'未找到游戏窗口（进程={self.exe_names}, 类={self.window_class}, 可见={require_visible}{denied_hint}）'
            )
        best = matches[0]
        self._cached_hwnd = best.hwnd
        self._cached_pid = best.pid
        self._cached_exe_name = best.exe_name
        return best


def find_viewport_hwnd(parent_hwnd: int) -> int:
    """定位 UE5 主窗口下的最大可见子渲染视口句柄；若无子视口则回退返回主窗口句柄。"""
    if not parent_hwnd or win32gui is None:
        return int(parent_hwnd)
    best_hwnd = int(parent_hwnd)
    best_area = -1

    def _visit_child(child_hwnd: int, _extra: object) -> bool:
        nonlocal best_hwnd, best_area
        try:
            if not win32gui.IsWindowVisible(child_hwnd):
                return True
            left, top, right, bottom = win32gui.GetClientRect(child_hwnd)
            area = max(0, right - left) * max(0, bottom - top)
            if area > best_area:
                best_area = area
                best_hwnd = int(child_hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(int(parent_hwnd), _visit_child, None)
    except Exception:
        return int(parent_hwnd)
    return best_hwnd
