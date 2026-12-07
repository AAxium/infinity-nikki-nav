"""无限暖暖独立动态采集系统命令行主入口（零 OK-script、零 PySide6、零 pynput 依赖）。

用法示例：
  - 离线干跑冒烟（不触碰真实游戏窗口与硬件输入）：
      python start_nav.py --dry-run --goal stardust=2 --max-ticks 20
  - 实机窗口绑定运行：
      python start_nav.py --goal stardust=10,starlight_crystal=5 --db data/nav.db --seed-routes routes
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import AppRuntimeConfig, AutonomousCollectorApp, snapshot_to_dict  # noqa: E402
from core.task import TaskState  # noqa: E402


def parse_goal_spec(spec: str) -> Dict[str, int]:
    """解析形如 'stardust=10,starlight_crystal=5' 的多材料配额字符串。"""
    out: Dict[str, int] = {}
    for raw_item in (spec or '').split(','):
        item = raw_item.strip()
        if not item:
            continue
        if '=' not in item:
            raise ValueError(f'无效配额项（应为 material=count）: {item!r}')
        mat, count_str = item.split('=', 1)
        mat = mat.strip()
        count = int(count_str.strip())
        if not mat or count <= 0:
            raise ValueError(f'配额材料名不能为空且数量需 > 0: {item!r}')
        out[mat] = count
    if not out:
        raise ValueError('至少需指定一种采集材料配额，例如 --goal stardust=5')
    return out


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='无限暖暖独立动态视觉导航与资源采集系统（零 OK-script / 零 PySide6）'
    )
    parser.add_argument(
        '--goal',
        type=str,
        default='stardust=5',
        help='多材料配额，例如 stardust=10,starlight_crystal=5',
    )
    parser.add_argument(
        '--db',
        type=str,
        default='data/nav.db',
        help='SQLite WAL 数据库路径（dry-run 默认使用 :memory:，除非显式传入）',
    )
    parser.add_argument(
        '--seed-routes',
        type=str,
        default='routes',
        help='历史 routes/ 种子目录（空库时自动去序提取区域、传送点与独立资源点）',
    )
    parser.add_argument(
        '--region',
        type=str,
        default='wishfield',
        help='默认区域 ID（默认 wishfield）',
    )
    parser.add_argument(
        '--max-ticks',
        type=int,
        default=0,
        help='最大运行步数（0 表示不限制，dry-run 默认 200）',
    )
    parser.add_argument(
        '--max-duration',
        type=float,
        default=1800.0,
        help='最大运行时长（秒）',
    )
    parser.add_argument(
        '--dt',
        type=float,
        default=0.1,
        help='单步时间步长（秒）',
    )
    parser.add_argument(
        '--telemetry',
        type=str,
        default='',
        help='遥测快照 JSON 输出路径（非 dry-run 默认 cache/nav_runtime_telemetry.json）',
    )
    parser.add_argument(
        '--control-inbox',
        type=str,
        default='',
        help='控制台指令信箱路径（非 dry-run 默认 cache/nav_control_inbox.json）',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='启用离线仿真干跑模式（零物理键鼠发送，不触碰真实窗口）',
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    target_counts = parse_goal_spec(args.goal)

    dry_run = bool(args.dry_run)
    if dry_run and args.db == 'data/nav.db':
        db_path = Path(':memory:')
    else:
        db_path = Path(args.db)

    telemetry_path: Optional[Path]
    if args.telemetry:
        telemetry_path = Path(args.telemetry)
    else:
        telemetry_path = None if dry_run else Path('cache/nav_runtime_telemetry.json')

    inbox_path: Optional[Path]
    if args.control_inbox:
        inbox_path = Path(args.control_inbox)
    else:
        inbox_path = None if dry_run else Path('cache/nav_control_inbox.json')

    seed_dir = Path(args.seed_routes) if args.seed_routes else None
    cfg = AppRuntimeConfig(
        db_path=db_path,
        routes_seed_dir=seed_dir,
        region_id=args.region,
        telemetry_path=telemetry_path,
        control_inbox_path=inbox_path,
        dry_run=dry_run,
        max_task_duration_sec=float(args.max_duration),
        enable_hotkey_monitor=not dry_run,
    )

    with AutonomousCollectorApp(cfg) as app:
        if not dry_run and not app.has_game_window():
            print('未检测到运行中的无限暖暖游戏窗口，已安全退出（未发送任何键鼠输入）。')
            return 0

        app.start_collection(target_counts=target_counts, now_ts=0.0)
        max_ticks = int(args.max_ticks) if int(args.max_ticks) > 0 else (200 if dry_run else 1000000)
        dt = max(0.01, float(args.dt))
        last_snap = app.engine._snapshot(0.0)

        for _ in range(max_ticks):
            last_snap = app.tick(dt_sec=dt)
            if last_snap.state in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                break
            if not dry_run:
                time.sleep(dt)

        summary = snapshot_to_dict(
            last_snap,
            dry_run=dry_run,
            is_stopped=app.safety_guard.is_stopped,
            stop_reason=app.safety_guard.stop_reason,
            window_found=app.has_game_window(),
            seed_stats=app.seed_stats,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
