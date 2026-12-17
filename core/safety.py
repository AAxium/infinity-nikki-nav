"""独立全局安全熔断总线（零 OK-script、零 pynput 依赖）。

核心能力：
1. 后台守护线程轮询 Win32 `GetAsyncKeyState`，监听物理急停热键（默认 VK_F12 / VK_END）。
2. 一旦触发（物理热键或外部调用 `trigger_estop`），立即置位全局 `threading.Event` 并记录 `stop_reason`。
3. 窗口失焦检查 `is_action_allowed(is_foreground)`：游戏不在前台或急停激活时立即阻断一切键鼠动作。
4. 受控 `reset()`：仅允许人工显式解除急停锁定并清空原因。
"""
from __future__ import annotations

import ctypes
from datetime import datetime
import json
from pathlib import Path
import threading
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

# Windows 虚拟键码
VK_F12: int = 0x7B
VK_END: int = 0x23

# 硬编码安全步长上限
HARD_MAX_STEP_DURATION_S: float = 1.0

DEFAULT_ESTOP_SIGNAL_FILE = (
    Path(__file__).resolve().parents[1] / 'logs' / 'control' / 'emergency_stop.json'
)


def default_get_async_key_state(vk_code: int) -> int:
    """调用 Win32 user32.GetAsyncKeyState 查询按键状态（最高位 0x8000 表示按下）。"""
    try:
        return int(ctypes.windll.user32.GetAsyncKeyState(int(vk_code)))
    except Exception:
        return 0


class SafetyGuard:
    """独立全局安全守卫与物理急停总线。"""

    def __init__(
        self,
        emergency_vks: Sequence[int] = (VK_F12, VK_END),
        poll_interval_s: float = 0.03,
        key_state_fn: Optional[Callable[[int], int]] = None,
        signal_file: Optional[Path] = None,
        watch_signal_file: bool = False,
        on_estop: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._emergency_vks: Tuple[int, ...] = tuple(int(vk) for vk in emergency_vks)
        self._poll_interval_s: float = max(0.01, min(float(poll_interval_s), 0.2))
        self._key_state_fn: Callable[[int], int] = key_state_fn or default_get_async_key_state
        self._signal_file: Path = Path(signal_file) if signal_file is not None else DEFAULT_ESTOP_SIGNAL_FILE
        self._watch_signal_file: bool = bool(watch_signal_file)
        self._on_estop = on_estop
        self._on_estop_callbacks: List[Callable[[str], None]] = []
        if on_estop is not None:
            self._on_estop_callbacks.append(on_estop)

        self._lock = threading.Lock()
        self._estop_event = threading.Event()
        self._stop_reason: Optional[str] = None
        self._triggered_at: Optional[str] = None
        self._trigger_count: int = 0

        self._monitor_stop = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None

    # ---------------- 状态属性 ----------------

    @property
    def estop_event(self) -> threading.Event:
        """全局急停事件（任意模块可非阻塞轮询或等待）。"""
        return self._estop_event

    @property
    def is_stopped(self) -> bool:
        return self._estop_event.is_set()

    @property
    def stop_reason(self) -> Optional[str]:
        with self._lock:
            return self._stop_reason

    @property
    def triggered_at(self) -> Optional[str]:
        with self._lock:
            return self._triggered_at

    @property
    def trigger_count(self) -> int:
        with self._lock:
            return self._trigger_count

    def add_on_estop(self, callback: Callable[[str], None]) -> None:
        """线程安全注册急停回调（支持多个监听方，例如 SafeInputExecutor 自动全键释放）。"""
        with self._lock:
            if callback not in self._on_estop_callbacks:
                self._on_estop_callbacks.append(callback)

    def remove_on_estop(self, callback: Callable[[str], None]) -> None:
        """移除已注册的急停回调。"""
        with self._lock:
            self._on_estop_callbacks = [cb for cb in self._on_estop_callbacks if cb != callback]

    # ---------------- 急停触发与受控重置 ----------------

    def trigger_estop(self, reason: str = 'external_estop') -> bool:
        """触发全局急停。首次置位返回 True，已处于急停态时保持首次原因并返回 False。"""
        callbacks: List[Callable[[str], None]] = []
        resolved_reason = str(reason or 'emergency_stop')
        with self._lock:
            already = self._estop_event.is_set()
            if not already:
                self._stop_reason = resolved_reason
                self._triggered_at = datetime.now().isoformat(timespec='seconds')
                self._trigger_count += 1
                self._estop_event.set()
                callbacks = list(self._on_estop_callbacks)
        for callback in callbacks:
            try:
                callback(resolved_reason)
            except Exception:
                pass
        return not already

    def reset(self) -> None:
        """受控重置急停状态（仅允许人工确认安全后显式调用）。"""
        with self._lock:
            self._estop_event.clear()
            self._stop_reason = None
            self._triggered_at = None

    def is_action_allowed(self, is_foreground: bool) -> bool:
        """检查当前是否允许发送键鼠动作：急停激活或游戏窗口失焦时一律阻断。"""
        if self._estop_event.is_set():
            return False
        if self.poll_once():
            return False
        if not bool(is_foreground):
            return False
        return True

    def status_dict(self) -> Dict[str, object]:
        with self._lock:
            return {
                'is_stopped': self._estop_event.is_set(),
                'stop_reason': self._stop_reason,
                'triggered_at': self._triggered_at,
                'trigger_count': self._trigger_count,
                'monitoring': bool(self._monitor_thread and self._monitor_thread.is_alive()),
            }

    # ---------------- 物理热键与共享信号轮询 ----------------

    def _check_signal_file(self) -> Optional[str]:
        if not self._watch_signal_file or not self._signal_file.is_file():
            return None
        try:
            data = json.loads(self._signal_file.read_text(encoding='utf-8'))
            if isinstance(data, dict) and bool(data.get('active')):
                return str(data.get('reason') or 'console_emergency_stop')
        except Exception:
            return None
        return None

    def poll_once(self) -> bool:
        """单次同步检查物理急停键（与可选共享信号文件）。若触发急停返回 True。"""
        if self._estop_event.is_set():
            return True
        for vk in self._emergency_vks:
            try:
                if self._key_state_fn(vk) & 0x8000:
                    key_name = 'VK_F12' if vk == VK_F12 else ('VK_END' if vk == VK_END else f'VK_{hex(vk)}')
                    self.trigger_estop(f'hotkey_{key_name}')
                    return True
            except Exception:
                continue
        sig_reason = self._check_signal_file()
        if sig_reason:
            self.trigger_estop(sig_reason)
            return True
        return False

    def start_monitoring(self) -> None:
        """启动后台守护线程持续监听物理急停热键（daemon=True，绝不阻塞进程退出）。"""
        with self._lock:
            if self._monitor_thread is not None and self._monitor_thread.is_alive():
                return
            self._monitor_stop.clear()
            self._monitor_thread = threading.Thread(
                target=self._monitor_loop,
                name='core-safety-hotkey-monitor',
                daemon=True,
            )
            self._monitor_thread.start()

    def stop_monitoring(self, timeout_s: float = 1.0) -> None:
        """停止后台热键监听线程。"""
        self._monitor_stop.set()
        thread = self._monitor_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)

    def _monitor_loop(self) -> None:
        while not self._monitor_stop.is_set():
            if not self._estop_event.is_set():
                self.poll_once()
            self._monitor_stop.wait(self._poll_interval_s)

    def __enter__(self) -> 'SafetyGuard':
        self.start_monitoring()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop_monitoring()
