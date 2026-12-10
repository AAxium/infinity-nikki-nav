"""实机输入通道自动探测工具（零 OK-script / 零 PySide6 / 零 pynput 依赖）。

依次使用标准 Win32 / 虚拟手柄输入通道（dev_compat / scancode / hwnd_msg / xinput）
对运行中的《无限暖暖》窗口执行受控 0.35 秒 W 前进 + 小幅视角微调，
对比操作前后画面的像素平均绝对差（MAD），自动判定哪些输入通道有效生效。

安全红线：
  - 绑定 SafetyGuard（F12 / End 物理急停），任何异常或急停触发均在 finally 中全键释放。
  - 若未检测到可访问的游戏窗口或窗口未处于前台，直接安全退出（退出码 0，零键鼠发送）。
  - 仅使用标准 Win32 / XInput 接口，不执行任何提权绕过操作；若游戏以管理员权限运行，
    请在管理员 PowerShell 中运行本脚本。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import ControlCommand  # noqa: E402
from core.input_ctrl import (  # noqa: E402
    CaptureError,
    GameWindowLocator,
    HwndMessageKeyboardDriver,
    SafeInputExecutor,
    Win32BitBltCapture,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowNotFoundError,
    XInputGamepadDriver,
    find_viewport_hwnd,
)
from core.safety import SafetyGuard, VK_END, VK_F12  # noqa: E402

DEFAULT_PROBE_CHANNELS: Tuple[str, ...] = ('dev_compat', 'scancode', 'hwnd_msg', 'xinput')


def compute_frame_mad(before_bgr: np.ndarray, after_bgr: np.ndarray) -> Tuple[float, float]:
    """计算全画幅与左上角小地图区域的像素平均绝对差（MAD）。"""
    if before_bgr is None or after_bgr is None or before_bgr.shape != after_bgr.shape:
        return 0.0, 0.0
    diff = np.abs(before_bgr.astype(np.float32) - after_bgr.astype(np.float32))
    full_mad = float(np.mean(diff))
    h, w = before_bgr.shape[:2]
    mh = min(h, max(1, int(round(h * 0.28))))
    mw = min(w, max(1, int(round(w * 0.20))))
    minimap_mad = float(np.mean(diff[:mh, :mw]))
    return round(full_mad, 3), round(minimap_mad, 3)


def _default_driver_factory(channel: str, viewport_hwnd: int) -> Tuple[Any, Any, Optional[str]]:
    """按通道名构造 (keyboard_driver, mouse_driver, unavailable_reason)。"""
    if channel == 'dev_compat':
        return (
            Win32KeyboardDriver(register_atexit=False, mode='dev_compat'),
            Win32MouseDriver(pixels_per_deg=6.0),
            None,
        )
    if channel == 'scancode':
        return (
            Win32KeyboardDriver(register_atexit=False, mode='scancode'),
            Win32MouseDriver(pixels_per_deg=6.0),
            None,
        )
    if channel == 'hwnd_msg':
        return (
            HwndMessageKeyboardDriver(hwnd=int(viewport_hwnd), register_atexit=False),
            Win32MouseDriver(pixels_per_deg=6.0),
            None,
        )
    if channel == 'xinput':
        pad = XInputGamepadDriver(register_atexit=False)
        if not pad.is_available:
            return None, None, 'vgamepad_not_installed'
        return pad, pad, None
    return None, None, f'unsupported_channel:{channel}'


def _try_focus_window(hwnd: int) -> bool:
    """使用标准 Win32 API 尝试前置激活目标窗口。"""
    if not hwnd or sys.platform != 'win32':
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        user32.ShowWindow(int(hwnd), 9)  # SW_RESTORE
        user32.SetForegroundWindow(int(hwnd))
        return True
    except Exception:
        return False


def probe_input_channels(
    *,
    channels: Sequence[str] = DEFAULT_PROBE_CHANNELS,
    hold_sec: float = 0.35,
    yaw_dx: int = 24,
    mad_threshold: float = 2.0,
    focus_game: bool = True,
    window_keywords: Sequence[str] = ('无限暖暖', '暖暖'),
    locator: Optional[Any] = None,
    capturer: Optional[Any] = None,
    safety_guard: Optional[SafetyGuard] = None,
    driver_factory: Optional[Callable[[str, int], Tuple[Any, Any, Optional[str]]]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """依次测试各标准输入通道对游戏画面的实际响应，返回结构化 JSON 字典。"""
    guard = safety_guard or SafetyGuard(emergency_vks=(VK_F12, VK_END))
    own_capturer = False
    if locator is None:
        escaped = '|'.join(re.escape(k) for k in window_keywords if k)
        title_pat = re.compile(escaped) if escaped else None
        locator = GameWindowLocator(title_pattern=title_pat, ensure_dpi_aware=True)
    if capturer is None:
        capturer = Win32BitBltCapture(locator=locator)
        own_capturer = True
    factory = driver_factory or _default_driver_factory

    report: Dict[str, Any] = {
        'schema_version': 'input_channel_probe_v1',
        'timestamp': datetime.now().isoformat(timespec='seconds'),
        'status': 'ok',
        'window_found': False,
        'window_title': None,
        'window_hwnd': 0,
        'viewport_hwnd': 0,
        'is_foreground': False,
        'inputs_sent': 0,
        'mad_threshold': float(mad_threshold),
        'channels': [],
        'recommended_backend': None,
        'notes': [],
    }

    try:
        try:
            win = locator.locate()
        except WindowNotFoundError:
            win = None

        if win is None or getattr(win, 'is_minimized', False):
            report['status'] = 'no_game_window'
            report['notes'].append(
                '未检测到可访问的《无限暖暖》窗口（若游戏已启动且以管理员权限运行，请改用管理员 PowerShell 运行本探针）。'
            )
            return report

        report['window_found'] = True
        report['window_title'] = getattr(win, 'title', '')
        report['window_hwnd'] = int(getattr(win, 'hwnd', 0))
        viewport_hwnd = find_viewport_hwnd(int(getattr(win, 'hwnd', 0))) if report['window_hwnd'] else 0
        report['viewport_hwnd'] = int(viewport_hwnd)

        if focus_game and not getattr(win, 'is_foreground', False):
            _try_focus_window(report['window_hwnd'])
            sleep_fn(0.25)
            try:
                win = locator.locate()
            except WindowNotFoundError:
                win = None

        if win is None or not getattr(win, 'is_foreground', False):
            report['status'] = 'window_not_foreground'
            report['is_foreground'] = False
            report['notes'].append('游戏窗口未处于前台，为避免误操作已跳过全部输入测试（inputs_sent=0）。')
            return report
        report['is_foreground'] = True

        for ch in channels:
            ch_name = str(ch).strip().lower()
            if guard.poll_once() or guard.is_stopped:
                report['status'] = 'aborted_by_safety_guard'
                report['notes'].append(f'触发安全急停（{guard.stop_reason}），已中止后续通道探测。')
                break

            kb, mouse, unavail_reason = factory(ch_name, viewport_hwnd)
            if unavail_reason is not None or kb is None or mouse is None:
                report['channels'].append(
                    {
                        'channel': ch_name,
                        'status': 'unavailable',
                        'effective': False,
                        'frame_mad': 0.0,
                        'minimap_mad': 0.0,
                        'reason': unavail_reason or 'driver_init_failed',
                    }
                )
                continue

            executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)
            try:
                pkt_before = capturer.capture()
                before_bgr = pkt_before.norm_bgr
            except (CaptureError, WindowNotFoundError) as exc:
                report['channels'].append(
                    {
                        'channel': ch_name,
                        'status': 'capture_failed',
                        'effective': False,
                        'frame_mad': 0.0,
                        'minimap_mad': 0.0,
                        'reason': str(exc),
                    }
                )
                continue

            aborted_here = False
            err_msg: Optional[str] = None
            try:
                ok_cmd, cmd_reason = executor.execute_command(
                    ControlCommand(move_vec=(0.0, 1.0), yaw_delta_deg=0.0),
                    is_foreground=True,
                )
                if not ok_cmd:
                    aborted_here = True
                    err_msg = cmd_reason
                else:
                    report['inputs_sent'] += 1
                    # 分段保持，期间高频轮询急停热键
                    step_dt = 0.05
                    elapsed = 0.0
                    while elapsed < float(hold_sec):
                        if guard.poll_once() or guard.is_stopped:
                            aborted_here = True
                            err_msg = f'estop:{guard.stop_reason or "stopped"}'
                            break
                        dt = min(step_dt, float(hold_sec) - elapsed)
                        sleep_fn(dt)
                        elapsed += dt
                    if not aborted_here and yaw_dx != 0:
                        allowed, guard_reason = executor.enforce_guard(is_foreground=True)
                        if not allowed:
                            aborted_here = True
                            err_msg = guard_reason
                        else:
                            mouse.move_relative(int(yaw_dx), 0)
                            report['inputs_sent'] += 1
            except Exception as exc:
                err_msg = str(exc)
            finally:
                try:
                    kb.release_all()
                except Exception:
                    pass

            if aborted_here:
                report['status'] = 'aborted_by_safety_guard'
                report['channels'].append(
                    {
                        'channel': ch_name,
                        'status': 'aborted',
                        'effective': False,
                        'frame_mad': 0.0,
                        'minimap_mad': 0.0,
                        'reason': err_msg or 'emergency_stop',
                    }
                )
                break

            sleep_fn(0.10)
            try:
                pkt_after = capturer.capture()
                after_bgr = pkt_after.norm_bgr
            except (CaptureError, WindowNotFoundError) as exc:
                report['channels'].append(
                    {
                        'channel': ch_name,
                        'status': 'capture_after_failed',
                        'effective': False,
                        'frame_mad': 0.0,
                        'minimap_mad': 0.0,
                        'reason': str(exc),
                    }
                )
                continue

            full_mad, minimap_mad = compute_frame_mad(before_bgr, after_bgr)
            effective = bool(err_msg is None and full_mad >= float(mad_threshold))
            report['channels'].append(
                {
                    'channel': ch_name,
                    'status': 'ok' if err_msg is None else 'error',
                    'effective': effective,
                    'frame_mad': full_mad,
                    'minimap_mad': minimap_mad,
                    'reason': err_msg,
                }
            )
            if effective and report['recommended_backend'] is None:
                report['recommended_backend'] = ch_name
            sleep_fn(0.15)

        if report['status'] == 'ok' and report['recommended_backend'] is None:
            report['notes'].append(
                '所有已测试软件键鼠通道均未检测到明显画面位移（MAD < 阈值）。'
                '可尝试：1) 安装 ViGEmBus + vgamepad 使用 --input-backend xinput；'
                '2) 使用外接 USB HID 串口模拟器 --input-backend serial_hid --serial-port COMx；'
                '3) 使用纯只读视觉领航模式 --assist-mode。'
            )
        return report
    finally:
        if own_capturer:
            try:
                capturer.close()
            except Exception:
                pass


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='实机输入通道自动探测工具（受控 0.35s W + 视角微调 + 像素 MAD 判定，支持 F12/End 急停）'
    )
    parser.add_argument(
        '--channels',
        type=str,
        default=','.join(DEFAULT_PROBE_CHANNELS),
        help='待测通道列表，逗号分隔，默认 dev_compat,scancode,hwnd_msg,xinput',
    )
    parser.add_argument('--hold-sec', type=float, default=0.35, help='每个通道按住 W 时长（秒），默认 0.35')
    parser.add_argument('--yaw-dx', type=int, default=24, help='每个通道水平视角微调像素，默认 24')
    parser.add_argument('--mad-threshold', type=float, default=2.0, help='判定通道有效的画面 MAD 阈值，默认 2.0')
    parser.add_argument('--no-focus', action='store_true', help='禁用自动前置游戏窗口')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    ch_list = tuple(c.strip() for c in str(args.channels).split(',') if c.strip())
    result = probe_input_channels(
        channels=ch_list or DEFAULT_PROBE_CHANNELS,
        hold_sec=float(args.hold_sec),
        yaw_dx=int(args.yaw_dx),
        mad_threshold=float(args.mad_threshold),
        focus_game=(not bool(args.no_focus)),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
