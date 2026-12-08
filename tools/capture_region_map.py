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
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import NORM_HEIGHT, NORM_WIDTH  # noqa: E402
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
    """解析形如 '2x2' 或 '3x3' 的抓图网格规格 -> (cols, rows)。"""
    parts = str(spec).lower().strip().split('x')
    if len(parts) != 2:
        raise ValueError(f'无效网格格式（应为 COLSxROWS，如 2x2）: {spec!r}')
    cols, rows = int(parts[0]), int(parts[1])
    if cols < 1 or rows < 1 or cols > 6 or rows > 6:
        raise ValueError(f'网格尺寸超出安全范围 [1..6]: {spec!r}')
    return cols, rows


def _frame_mad(img_a: np.ndarray, img_b: np.ndarray) -> float:
    if img_a.shape != img_b.shape:
        img_b = cv2.resize(img_b, (img_a.shape[1], img_a.shape[0]), interpolation=cv2.INTER_AREA)
    return float(np.mean(np.abs(img_a.astype(np.float32) - img_b.astype(np.float32))))


def _compute_safe_drag_endpoints(direction: str, drag_ratio: float) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """计算地图中央安全区内的鼠标左键拖拽起止归一化坐标（避开四周 UI 侧边栏与角落按钮）。"""
    ratio = max(0.10, min(0.55, float(drag_ratio)))
    cx, cy = NORM_WIDTH * 0.5, NORM_HEIGHT * 0.5
    # 限制在安全内框 [200..760] x [110..430] 内
    half_dx = min(260.0, NORM_WIDTH * ratio * 0.5)
    half_dy = min(150.0, NORM_HEIGHT * ratio * 0.5)
    # 视图向右移 -> 鼠标向左拖；视图向左移 -> 鼠标向右拖；视图向下移 -> 鼠标向上拖
    if direction == 'right':
        return (cx + half_dx, cy), (cx - half_dx, cy)
    if direction == 'left':
        return (cx - half_dx, cy), (cx + half_dx, cy)
    if direction == 'down':
        return (cx, cy + half_dy), (cx, cy - half_dy)
    if direction == 'up':
        return (cx, cy - half_dy), (cx, cy + half_dy)
    raise ValueError(f'不支持的平移方向: {direction!r}')


def capture_region_map_grid(
    region_id: str,
    out_dir: str | Path,
    *,
    grid: Tuple[int, int] = (2, 2),
    drag_ratio: float = 0.38,
    drag_steps: int = 16,
    drag_step_delay_sec: float = 0.015,
    pan_key_hold_sec: float = 0.55,
    settle_sec: float = 0.40,
    mad_threshold: float = 1.5,
    locator: Optional[GameWindowLocator] = None,
    capturer: Optional[CaptureBackend] = None,
    executor: Optional[SafeInputExecutor] = None,
    safety_guard: Optional[SafetyGuard] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """在确认游戏窗口前台且处于大地图界面后，使用鼠标左键平滑拖拽按网格抓取重叠地图切片并实时校验 MAD 位移。"""
    _ = pan_key_hold_sec  # 保留参数签名向后兼容
    guard = safety_guard or (executor.safety_guard if executor is not None else SafetyGuard(emergency_vks=(VK_F12, VK_END)))
    own_executor = executor is None
    if executor is None:
        kb = Win32KeyboardDriver(register_atexit=True)
        ms = Win32MouseDriver()
        executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms)

    win_locator = locator or GameWindowLocator(ensure_dpi_aware=True)
    cap_backend = capturer or Win32BitBltCapture(locator=win_locator)

    def _safe_abort(
        status: str,
        message: str,
        saved: List[str],
        tiles: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        executor.keyboard.release_all()
        return {
            'region_id': str(region_id),
            'status': status,
            'message': message,
            'captured_count': len(saved),
            'saved_files': saved,
            'pan_effective': False if tiles else None,
            'tiles': tiles,
            'safety_stopped': bool(guard.is_stopped),
            'stop_reason': guard.stop_reason,
        }

    # 1. 前置安全门控：急停检查 + 游戏窗口存在与前台校验
    if guard.poll_once() or guard.is_stopped:
        return _safe_abort('aborted_estop', f'急停已激活: {guard.stop_reason}', [], [])

    try:
        win = win_locator.locate()
    except WindowNotFoundError:
        win = None
    if win is None or win.is_minimized:
        return _safe_abort('no_game_window', '未检测到运行中的《无限暖暖》游戏窗口，已安全退出（未发送任何键鼠）。', [], [])
    if not win.is_foreground:
        return _safe_abort('window_not_foreground', '游戏窗口当前未处于前台焦点，已安全退出（未发送任何键鼠）。', [], [])

    # 2. 抓取首帧并校验当前确实处于大地图界面
    try:
        first_pkt = cap_backend.capture()
    except CaptureError as exc:
        return _safe_abort('capture_failed', f'画面捕获失败: {exc}', [], [])

    if not first_pkt.is_foreground:
        return _safe_abort('window_not_foreground', '捕获帧显示游戏窗口已失焦，已安全退出。', [], [])

    ok_map, metrics = is_full_map_screen(first_pkt.raw_bgr)
    if not ok_map:
        return _safe_abort(
            'not_in_map_screen',
            f'当前游戏画面未处于大地图界面（请先按 M 键打开大地图再运行）: {metrics}',
            [],
            [],
        )

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    cols, rows = int(grid[0]), int(grid[1])
    saved: List[str] = []
    tiles: List[Dict[str, Any]] = []
    ineffective_steps = 0

    def _save_tile(img_bgr: np.ndarray, r_idx: int, c_idx: int, mad: Optional[float]) -> None:
        nonlocal ineffective_steps
        fpath = out_path / f'{region_id}_r{r_idx}_c{c_idx}.png'
        cv2.imencode('.png', img_bgr)[1].tofile(str(fpath))
        saved.append(str(fpath))
        step_ok = True if mad is None else bool(mad >= float(mad_threshold))
        if mad is not None and not step_ok:
            ineffective_steps += 1
        tiles.append({
            'row': int(r_idx),
            'col': int(c_idx),
            'file': str(fpath),
            'mad_from_prev': None if mad is None else round(float(mad), 4),
            'pan_effective': step_ok,
        })
        if mad is not None:
            flag = 'OK' if step_ok else 'WARN:MAD<1.5(平移未生效/已达边界或需管理员权限)'
            print(f'[capture_region_map] ({r_idx},{c_idx}) MAD={mad:.4f} [{flag}]', file=sys.stderr, flush=True)

    def _drag_step(direction: str) -> Optional[Dict[str, Any]]:
        if guard.poll_once() or guard.is_stopped:
            return _safe_abort('aborted_estop', f'抓图过程中触发急停: {guard.stop_reason}', saved, tiles)
        try:
            w_cur = win_locator.locate()
        except WindowNotFoundError:
            w_cur = None
        if w_cur is None or not w_cur.is_foreground:
            return _safe_abort('aborted_unfocused', '抓图过程中游戏窗口失焦，已立即松开按键并中止。', saved, tiles)
        if not guard.is_action_allowed(is_foreground=True):
            return _safe_abort('aborted_safety_gate', '安全门控拒绝发送输入，已安全中止。', saved, tiles)

        start_norm, end_norm = _compute_safe_drag_endpoints(direction, drag_ratio=drag_ratio)

        def _should_abort_mid_drag() -> bool:
            if guard.poll_once() or guard.is_stopped:
                return True
            try:
                w_mid = win_locator.locate()
            except WindowNotFoundError:
                return True
            return (w_mid is None) or (not w_mid.is_foreground)

        completed = executor.mouse.drag_norm(
            start_norm,
            end_norm,
            client_rect=w_cur.client_rect,
            button='left',
            steps=int(drag_steps),
            step_delay_sec=float(drag_step_delay_sec),
            abort_check=_should_abort_mid_drag,
        )
        if not completed:
            if guard.is_stopped:
                return _safe_abort('aborted_estop', f'拖拽中途触发急停并已松开鼠标左键: {guard.stop_reason}', saved, tiles)
            return _safe_abort('aborted_unfocused', '拖拽中途游戏窗口失焦，已立即松开鼠标左键并中止。', saved, tiles)

        sleep_fn(float(settle_sec))
        return None

    try:
        prev_bgr = first_pkt.raw_bgr
        _save_tile(prev_bgr, 0, 0, mad=None)
        # 蛇形网格鼠标拖拽抓图（左->右，下移，右->左）
        for r in range(rows):
            col_order = range(cols) if (r % 2 == 0) else range(cols - 1, -1, -1)
            col_list = list(col_order)
            for idx_in_row, c in enumerate(col_list):
                if r == 0 and c == 0:
                    continue
                if idx_in_row == 0 and r > 0:
                    err = _drag_step('down')
                    if err is not None:
                        return err
                else:
                    direction = 'right' if (r % 2 == 0) else 'left'
                    err = _drag_step(direction)
                    if err is not None:
                        return err

                if guard.poll_once() or guard.is_stopped:
                    return _safe_abort('aborted_estop', f'抓图过程中触发急停: {guard.stop_reason}', saved, tiles)
                try:
                    pkt = cap_backend.capture()
                except CaptureError as exc:
                    return _safe_abort('capture_failed', f'网格 ({r},{c}) 抓帧失败: {exc}', saved, tiles)
                if not pkt.is_foreground:
                    return _safe_abort('aborted_unfocused', '抓帧期间窗口失焦，已立即中止。', saved, tiles)

                mad = _frame_mad(prev_bgr, pkt.raw_bgr)
                _save_tile(pkt.raw_bgr, r, c, mad=mad)
                prev_bgr = pkt.raw_bgr
    finally:
        executor.keyboard.release_all()
        if own_executor:
            cap_backend.close()

    all_pan_effective = ineffective_steps == 0
    warning_msg = (
        None
        if all_pan_effective
        else f'检测到 {ineffective_steps} 步拖拽后相邻画面 MAD < {mad_threshold}（可能已达地图边界，或需以管理员身份运行以向游戏发送鼠标拖拽）。'
    )
    return {
        'region_id': str(region_id),
        'status': 'ok',
        'message': f'成功抓取 {len(saved)} 张大地图网格切片至 {out_path}',
        'captured_count': len(saved),
        'saved_files': saved,
        'drag_ratio': float(drag_ratio),
        'pan_effective': bool(all_pan_effective),
        'pan_warning': warning_msg,
        'tiles': tiles,
        'safety_stopped': False,
        'stop_reason': None,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='《无限暖暖》大地图受控鼠标左键拖拽抓图工具（F12/End 急停 + 失焦自动停止 + MAD 自检，零 OK-script）'
    )
    parser.add_argument('--region', required=True, type=str, help='区域 ID，例如 miraland 或 firework_isles')
    parser.add_argument('--out-dir', required=True, type=str, help='输出原始截图目录，例如 maps/raw/miraland')
    parser.add_argument('--grid', type=str, default='2x2', help='平移抓图网格（如 2x2 或 3x3），默认 2x2')
    parser.add_argument('--drag-ratio', type=float, default=0.38, help='单步鼠标拖拽幅度占画幅比例（默认 0.38，保留约 35%-50% 重叠区）')
    parser.add_argument('--drag-steps', type=int, default=16, help='单次拖拽平滑插值步数，默认 16')
    parser.add_argument('--settle', type=float, default=0.40, help='拖拽后稳定等待时长（秒），默认 0.40')
    parser.add_argument('--mad-threshold', type=float, default=1.5, help='相邻帧有效位移 MAD 判定阈值，默认 1.5')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    cols, rows = parse_grid_spec(args.grid)
    res = capture_region_map_grid(
        region_id=args.region,
        out_dir=Path(args.out_dir),
        grid=(cols, rows),
        drag_ratio=float(args.drag_ratio),
        drag_steps=int(args.drag_steps),
        settle_sec=float(args.settle),
        mad_threshold=float(args.mad_threshold),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
