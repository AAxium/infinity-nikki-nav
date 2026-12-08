"""实机游戏大地图受控自动平移抓图工具（零 OK-script、零 PySide6、零 pynput 依赖）。

硬性安全约束：
  1. 严格绑定 core.safety.SafetyGuard（F12 / End 物理级急停）与前台焦点检测；
  2. 抓图前必须验证目标游戏窗口存在、处于前台且当前画面已处于大地图界面；
  3. 若未检测到运行中的游戏窗口、窗口失焦、未打开大地图或触发急停，立即释放全部键鼠并安全退出（退出码 0），
     绝不向桌面盲发任何键鼠事件。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.input_ctrl import (  # noqa: E402
    CaptureBackend,
    CaptureError,
    GameWindowLocator,
    SafeInputExecutor,
    Win32BitBltCapture,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowNotFoundError,
)
from core.safety import SafetyGuard, VK_END, VK_F12  # noqa: E402
from tools.extract_map_from_video import is_full_map_screen  # noqa: E402


def parse_grid_spec(spec: str) -> Tuple[int, int]:
    """解析形如 '2x2' 或 '3x2' 的抓图网格规格 -> (cols, rows)。"""
    parts = str(spec).lower().strip().split('x')
    if len(parts) != 2:
        raise ValueError(f'无效网格格式（应为 COLSxROWS，如 2x2）: {spec!r}')
    cols, rows = int(parts[0]), int(parts[1])
    if cols < 1 or rows < 1 or cols > 6 or rows > 6:
        raise ValueError(f'网格尺寸超出安全范围 [1..6]: {spec!r}')
    return cols, rows


def capture_region_map_grid(
    region_id: str,
    out_dir: str | Path,
    *,
    grid: Tuple[int, int] = (2, 2),
    pan_key_hold_sec: float = 0.55,
    settle_sec: float = 0.35,
    locator: Optional[GameWindowLocator] = None,
    capturer: Optional[CaptureBackend] = None,
    executor: Optional[SafeInputExecutor] = None,
    safety_guard: Optional[SafetyGuard] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """在确认游戏窗口前台且处于大地图界面后，按网格受控平移并抓取重叠地图切片。"""
    guard = safety_guard or (executor.safety_guard if executor is not None else SafetyGuard(emergency_vks=(VK_F12, VK_END)))
    own_executor = executor is None
    if executor is None:
        kb = Win32KeyboardDriver(register_atexit=True)
        ms = Win32MouseDriver()
        executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms)

    win_locator = locator or GameWindowLocator(ensure_dpi_aware=True)
    cap_backend = capturer or Win32BitBltCapture(locator=win_locator)

    def _safe_abort(status: str, message: str, saved: List[str]) -> Dict[str, Any]:
        executor.keyboard.release_all()
        return {
            'region_id': str(region_id),
            'status': status,
            'message': message,
            'captured_count': len(saved),
            'saved_files': saved,
            'safety_stopped': bool(guard.is_stopped),
            'stop_reason': guard.stop_reason,
        }

    # 1. 前置安全门控：急停检查 + 游戏窗口存在与前台校验
    if guard.poll_once() or guard.is_stopped:
        return _safe_abort('aborted_estop', f'急停已激活: {guard.stop_reason}', [])

    try:
        win = win_locator.locate()
    except WindowNotFoundError:
        win = None
    if win is None or win.is_minimized:
        return _safe_abort('no_game_window', '未检测到运行中的《无限暖暖》游戏窗口，已安全退出（未发送任何键鼠）。', [])
    if not win.is_foreground:
        return _safe_abort('window_not_foreground', '游戏窗口当前未处于前台焦点，已安全退出（未发送任何键鼠）。', [])

    # 2. 抓取首帧并校验当前确实处于大地图界面
    try:
        first_pkt = cap_backend.capture()
    except CaptureError as exc:
        return _safe_abort('capture_failed', f'画面捕获失败: {exc}', [])

    if not first_pkt.is_foreground:
        return _safe_abort('window_not_foreground', '捕获帧显示游戏窗口已失焦，已安全退出。', [])

    ok_map, metrics = is_full_map_screen(first_pkt.raw_bgr)
    if not ok_map:
        return _safe_abort(
            'not_in_map_screen',
            f'当前游戏画面未处于大地图界面（请先按 M 键打开大地图再运行）: {metrics}',
            [],
        )

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    cols, rows = int(grid[0]), int(grid[1])
    saved: List[str] = []

    def _save_tile(img_bgr, r_idx: int, c_idx: int) -> None:
        fpath = out_path / f'{region_id}_r{r_idx}_c{c_idx}.png'
        cv2.imencode('.png', img_bgr)[1].tofile(str(fpath))
        saved.append(str(fpath))

    def _pan_step(key_name: str) -> Optional[Dict[str, Any]]:
        if guard.poll_once() or guard.is_stopped:
            return _safe_abort('aborted_estop', f'抓图过程中触发急停: {guard.stop_reason}', saved)
        try:
            w_cur = win_locator.locate()
        except WindowNotFoundError:
            w_cur = None
        if w_cur is None or not w_cur.is_foreground:
            return _safe_abort('aborted_unfocused', '抓图过程中游戏窗口失焦，已立即释放按键并中止。', saved)

        if not guard.is_action_allowed(is_foreground=True):
            return _safe_abort('aborted_safety_gate', '安全门控拒绝发送输入，已安全中止。', saved)
        executor.keyboard.key_down(key_name)
        sleep_fn(float(pan_key_hold_sec))
        executor.keyboard.key_up(key_name)
        sleep_fn(float(settle_sec))
        return None

    try:
        _save_tile(first_pkt.raw_bgr, 0, 0)
        # 蛇形网格平移抓图（左->右，下移，右->左）
        for r in range(rows):
            col_order = range(cols) if (r % 2 == 0) else range(cols - 1, -1, -1)
            col_list = list(col_order)
            for idx_in_row, c in enumerate(col_list):
                if r == 0 and c == 0:
                    continue
                if idx_in_row == 0 and r > 0:
                    err = _pan_step('S')
                    if err is not None:
                        return err
                else:
                    move_key = 'D' if (r % 2 == 0) else 'A'
                    err = _pan_step(move_key)
                    if err is not None:
                        return err

                if guard.poll_once() or guard.is_stopped:
                    return _safe_abort('aborted_estop', f'抓图过程中触发急停: {guard.stop_reason}', saved)
                try:
                    pkt = cap_backend.capture()
                except CaptureError as exc:
                    return _safe_abort('capture_failed', f'网格 ({r},{c}) 抓帧失败: {exc}', saved)
                if not pkt.is_foreground:
                    return _safe_abort('aborted_unfocused', '抓帧期间窗口失焦，已立即中止。', saved)
                _save_tile(pkt.raw_bgr, r, c)
    finally:
        executor.keyboard.release_all()
        if own_executor:
            cap_backend.close()

    return {
        'region_id': str(region_id),
        'status': 'ok',
        'message': f'成功抓取 {len(saved)} 张大地图网格切片至 {out_path}',
        'captured_count': len(saved),
        'saved_files': saved,
        'safety_stopped': False,
        'stop_reason': None,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='《无限暖暖》大地图受控自动平移抓图工具（F12/End 急停 + 失焦自动停止，零 OK-script）'
    )
    parser.add_argument('--region', required=True, type=str, help='区域 ID，例如 miraland 或 firework_isles')
    parser.add_argument('--out-dir', required=True, type=str, help='输出原始截图目录，例如 maps/raw/miraland')
    parser.add_argument('--grid', type=str, default='2x2', help='平移抓图网格（如 2x2 或 3x2），默认 2x2')
    parser.add_argument('--pan-hold', type=float, default=0.55, help='单次平移按键时长（秒），默认 0.55')
    parser.add_argument('--settle', type=float, default=0.35, help='平移后稳定等待时长（秒），默认 0.35')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    cols, rows = parse_grid_spec(args.grid)
    res = capture_region_map_grid(
        region_id=args.region,
        out_dir=Path(args.out_dir),
        grid=(cols, rows),
        pan_key_hold_sec=float(args.pan_hold),
        settle_sec=float(args.settle),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
