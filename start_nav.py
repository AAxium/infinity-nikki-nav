"""无限暖暖独立动态采集系统命令行主入口（零 OK-script、零 PySide6、零 pynput 依赖）。

彻底脱离历史固定路线 routes/P1-P8.json，默认基于 maps/wishfield/ 独立底图资产与视频学习数据库运行。
用法示例：
  - 从大世界跑图视频自主学习资源点与可通行走廊：
      python start_nav.py --learn-video gameplay.mp4 --materials stardust,starlight_crystal --learn-only
  - 离线干跑冒烟（不触碰真实游戏窗口与硬件输入）：
      python start_nav.py --dry-run --goal stardust=2 --max-ticks 20
  - 实机窗口绑定运行：
      python start_nav.py --region star_sea --goal stardust=10,starlight_crystal=5 --db data/nav.db
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import AppRuntimeConfig, AutonomousCollectorApp, snapshot_to_dict  # noqa: E402
from core.input_ctrl import SUPPORTED_INPUT_BACKENDS  # noqa: E402
from core.task import TaskState, TaskTelemetrySnapshot  # noqa: E402
from core.vision import (  # noqa: E402
    MapCoordinateTransform,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VisionPipeline,
    discover_videos_in_dir,
)


def format_heartbeat_line(snap: TaskTelemetrySnapshot, now_str: Optional[str] = None) -> str:
    """格式化 1 Hz 结构化终端心跳行（含区域、坐标、朝向、目标、距离、指引方向与进度）。"""
    ts_label = now_str or datetime.now().strftime('%H:%M:%S')
    if snap.pose is not None and snap.pose.coord is not None:
        region = snap.pose.coord.region_id
        coord_str = f'({snap.pose.coord.x:.1f},{snap.pose.coord.y:.1f})'
        hdg_str = f'{snap.pose.heading_deg:.1f}°' if snap.pose.heading_deg is not None else '--'
    else:
        region = '--'
        coord_str = '(--,--)'
        hdg_str = '--'
    target_str = snap.active_target_id or '--'
    dist_str = f'{snap.target_distance:.1f}' if snap.target_distance is not None else '--'
    hint_str = snap.turn_hint or '--'
    done = sum(snap.collected_counts.values())
    total = sum(snap.target_counts.values())
    mode_tag = '[领航]' if snap.assist_mode else ''
    return (
        f'[{ts_label}] [{snap.state.value}]{mode_tag} {region} | 坐标{coord_str} '
        f'| 朝向 {hdg_str} | 目标 {target_str} | 距离 {dist_str} | 指引 {hint_str} | 进度 {done}/{total}'
    )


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
        description='无限暖暖独立动态视觉导航与资源采集系统（零 OK-script / 零 PySide6 / 零固定路线）'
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
        '--map-dir',
        type=str,
        default=None,
        help='独立底图资产目录（含 _manifest.json / _map-frame.png / _stations.json）',
    )
    parser.add_argument(
        '--profiles',
        type=str,
        default='configs/collectible_profiles.json',
        help='3D 大世界采集物视觉特征 JSON 配置路径',
    )
    parser.add_argument(
        '--learned-json',
        type=str,
        default='data/learned_world.json',
        help='视频学习导出的独立资源点 JSON 路径（空库时自动加载）',
    )
    parser.add_argument(
        '--learn-video',
        type=str,
        default='',
        help='可选：先从单个跑图录像执行纯大世界视觉学习，再保存至数据库',
    )
    parser.add_argument(
        '--videos',
        nargs='+',
        default=[],
        help='可选：按顺序从多集跑图录像连续学习并跨视频去重',
    )
    parser.add_argument(
        '--video-dir',
        type=str,
        default='',
        help='可选：自动扫描指定目录下的全部跑图录像并连续学习',
    )
    parser.add_argument(
        '--materials',
        type=str,
        default='starlight_pursuit,stardust,starlight_crystal',
        help='配合视频学习使用：要学习的材料列表',
    )
    parser.add_argument(
        '--sample-fps',
        type=float,
        default=2.0,
        help='配合 --learn-video 使用：视频抽帧帧率，默认 2.0 FPS',
    )
    parser.add_argument(
        '--learn-only',
        action='store_true',
        help='配合 --learn-video 使用：完成视频学习并输出报告后直接退出',
    )
    parser.add_argument(
        '--region',
        type=str,
        default='',
        help='可选：显式指定活动区域 ID（实机采集需指定，离线默认按目标材料节点数量选择）',
    )
    parser.add_argument(
        '--maps-root',
        type=str,
        default='maps',
        help='多区域底图根目录（启动时自动扫描注册全部有效区域，默认 maps）',
    )
    parser.add_argument(
        '--regions',
        type=str,
        default='',
        help='可选：多区域候选列表（如 miraland,firework_isles,star_sea）',
    )
    parser.add_argument('--max-seconds', type=float, default=0.0, help='采集循环实际秒数上限，当前步结束后受控停止（默认不限）')
    parser.add_argument('--max-ticks', type=int, default=0, help='最大运行步数（0 表示不限制，dry-run 默认 200）')
    parser.add_argument('--max-duration', type=float, default=1800.0, help='最大运行时长（秒）')
    parser.add_argument('--dt', type=float, default=0.1, help='单步时间步长（秒）')
    parser.add_argument('--telemetry', type=str, default='', help='遥测快照 JSON 输出路径')
    parser.add_argument('--control-inbox', type=str, default='', help='控制台指令信箱路径')
    parser.add_argument('--dry-run', action='store_true', help='启用离线仿真干跑模式（零物理键鼠发送）')
    parser.add_argument(
        '--probe-live',
        action='store_true',
        help='零输入实机定位自检：仅抓取当前游戏窗口 1 帧并输出小地图圆环、区域坐标、锁定尺度与置信度后退出',
    )
    parser.add_argument(
        '--focus-game',
        action='store_true',
        help='运行前通过 Win32 API 自动前置激活《无限暖暖》游戏窗口（免手动切窗）',
    )
    parser.add_argument(
        '--assist-mode',
        action='store_true',
        help='纯只读实机视觉领航模式（强制零键鼠注入，实时打印方向/距离指引并自动触碰销点）',
    )
    parser.add_argument(
        '--input-backend',
        type=str,
        choices=list(SUPPORTED_INPUT_BACKENDS),
        default='scancode',
        help='实机输入后端通道：scancode / dev_compat / hwnd_msg / xinput / serial_hid（默认 scancode）',
    )
    parser.add_argument(
        '--serial-port',
        type=str,
        default='',
        help='配合 --input-backend serial_hid 使用：USB HID 硬件模拟器串口号（如 COM3）',
    )
    parser.add_argument(
        '--trace-movement',
        action='store_true',
        help='启用轻量运动控制遥测录制（写入 cache/live_traces/trace_<timestamp>.jsonl，供 analyze_live_trace.py 量化调参）',
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not math.isfinite(args.max_seconds) or args.max_seconds < 0:
        parser.error('--max-seconds 必须为非负有限数')

    dry_run = bool(args.dry_run)
    probe_live = bool(args.probe_live)
    if (dry_run or probe_live) and args.db == 'data/nav.db':
        db_path = Path(':memory:')
    else:
        db_path = Path(args.db)

    telemetry_path: Optional[Path] = (
        Path(args.telemetry)
        if args.telemetry
        else (None if (dry_run or probe_live) else Path('cache/nav_runtime_telemetry.json'))
    )
    inbox_path: Optional[Path] = (
        Path(args.control_inbox)
        if args.control_inbox
        else (None if (dry_run or probe_live) else Path('cache/nav_control_inbox.json'))
    )
    learned_json = Path(args.learned_json) if args.learned_json else None
    preferred_mats: tuple[str, ...] = ()
    if not args.learn_only and not probe_live:
        try:
            preferred_mats = tuple(parse_goal_spec(args.goal).keys())
        except ValueError:
            preferred_mats = ()

    explicit_region = str(args.region or '').strip()
    # 点位数量无法证明玩家所在区域。显式选区时也要同步选择对应的底图。
    live_collection = not (dry_run or probe_live or args.learn_only or args.assist_mode)
    if live_collection and explicit_region in ('', 'auto'):
        parser.error('实机采集前请核对大地图并通过 --region 指定所在区域，点位数量不能用于定位')
    region_dir = explicit_region if explicit_region not in ('', 'auto') else 'wishfield'
    map_dir = Path(args.map_dir) if args.map_dir else Path(args.maps_root or 'maps') / region_dir
    if live_collection and not all((map_dir / name).is_file() for name in ('_manifest.json', '_map-frame.png')):
        parser.error('指定区域缺少底图或清单，请检查 --region 和 --map-dir')
    cfg = AppRuntimeConfig(
        db_path=db_path,
        map_dir=map_dir,
        maps_root=Path(args.maps_root) if args.maps_root else None,
        profiles_path=Path(args.profiles) if args.profiles else None,
        learned_world_json=learned_json,
        region_id=region_dir,
        auto_select_region=explicit_region in ('', 'auto'),
        preferred_materials=preferred_mats,
        telemetry_path=telemetry_path,
        control_inbox_path=inbox_path,
        dry_run=dry_run,
        assist_mode=bool(args.assist_mode),
        input_backend=str(args.input_backend),
        serial_port=str(args.serial_port or ''),
        trace_movement=bool(args.trace_movement),
        max_task_duration_sec=float(args.max_duration),
        enable_hotkey_monitor=(not dry_run and not probe_live),
    )

    with AutonomousCollectorApp(cfg) as app:
        if args.focus_game and not dry_run:
            app.focus_game_window()

        if probe_live:
            probe_res = app.probe_live_localization(region_id=explicit_region or None)
            print(json.dumps(probe_res, ensure_ascii=False, indent=2))
            return 0
        learn_inputs: List[Path] = []
        if args.learn_video:
            learn_inputs.append(Path(args.learn_video))
        for vp in args.videos or []:
            if vp:
                learn_inputs.append(Path(vp))
        if args.video_dir:
            learn_inputs.extend(discover_videos_in_dir(Path(args.video_dir)))

        if args.video_dir and not learn_inputs:
            print(f'目录 {args.video_dir!r} 中暂无可学习的视频文件，已安全退出。')
            return 0

        if learn_inputs:
            mats = tuple(m.strip() for m in args.materials.split(',') if m.strip())
            if len(learn_inputs) == 1 and not args.videos and not args.video_dir:
                report = app.learn_from_video(
                    learn_inputs[0],
                    materials=mats,
                    sample_fps=float(args.sample_fps),
                    export_json_path=learned_json,
                )
            else:
                import cv2
                import numpy as np

                active_rid = app.active_region_id
                active_reg = app._region_registry.get_region(active_rid)
                map_img = None
                if active_reg.base_map_path and Path(active_reg.base_map_path).is_file():
                    map_img = cv2.imdecode(np.fromfile(active_reg.base_map_path, dtype=np.uint8), cv2.IMREAD_COLOR)
                if map_img is None:
                    map_img = np.zeros((256, 256, 3), dtype=np.uint8)
                vision = app._vision_pipeline or VisionPipeline(
                    region_map=map_img,
                    transform=MapCoordinateTransform(
                        region_id=active_rid,
                        origin_px=(-float(active_reg.bounds.min_x), -float(active_reg.bounds.min_y)),
                    ),
                )
                learner = OpenWorldVideoLearner(
                    resource_manager=app.resource_manager,
                    terrain_map=app._terrain_maps[active_rid],
                    detector=app._detector,
                    vision_pipeline=vision,
                    config=VideoLearningConfig(
                        region_id=active_rid,
                        sample_fps=float(args.sample_fps),
                        target_materials=mats,
                    ),
                )
                report = learner.learn_from_videos(learn_inputs, export_json_path=learned_json)
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            if args.learn_only:
                return 0

        target_counts = parse_goal_spec(args.goal)
        if not dry_run and not app.has_game_window():
            print('未检测到运行中的无限暖暖游戏窗口，已安全退出（未发送任何键鼠输入）。')
            return 0

        app.start_collection(target_counts=target_counts, now_ts=0.0)
        max_ticks = int(args.max_ticks) if int(args.max_ticks) > 0 else (200 if dry_run else 1000000)
        dt = max(0.01, float(args.dt))
        last_snap = app.engine._snapshot(0.0)
        started = time.monotonic()
        deadline = started + args.max_seconds if args.max_seconds else math.inf
        last_hb_wall = started - 1.0

        for _ in range(max_ticks):
            if time.monotonic() >= deadline:
                last_snap = app.request_stop(reason='TIME_LIMIT')
                break
            last_snap = app.tick(dt_sec=dt)
            now_wall = time.monotonic()
            if not dry_run and (now_wall - last_hb_wall) >= 1.0:
                print(format_heartbeat_line(last_snap), file=sys.stderr, flush=True)
                last_hb_wall = now_wall
            if last_snap.state in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                break
            if not dry_run:
                time.sleep(min(dt, max(0.0, deadline - time.monotonic())))

        summary = snapshot_to_dict(
            last_snap,
            dry_run=dry_run,
            is_stopped=app.safety_guard.is_stopped,
            stop_reason=app.safety_guard.stop_reason,
            window_found=app.has_game_window(),
            seed_stats=app.seed_stats,
        )
        summary['wall_elapsed_sec'] = round(time.monotonic() - started, 3)
        if args.trace_movement:
            summary['trace_file'] = str(app.trace_file_path)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
