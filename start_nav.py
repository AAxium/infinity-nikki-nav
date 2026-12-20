"""无限暖暖独立动态采集系统命令行主入口（零 OK-script、零 PySide6、零 pynput 依赖）。

彻底脱离历史固定路线 routes/P1-P8.json，默认基于 maps/wishfield/ 独立底图资产与视频学习数据库运行。
用法示例：
  - 从大世界跑图视频自主学习资源点与可通行走廊：
      python start_nav.py --learn-video gameplay.mp4 --materials stardust,starlight_crystal --learn-only
  - 离线干跑冒烟（不触碰真实游戏窗口与硬件输入）：
      python start_nav.py --dry-run --goal stardust=2 --max-ticks 20
  - 实机窗口绑定运行：
      python start_nav.py --goal stardust=10,starlight_crystal=5 --db data/nav.db
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import json
from pathlib import Path
import sys
import time
from typing import Callable, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.cli_encoding import configure_utf8_streams  # noqa: E402
from core.app import AppRuntimeConfig, AutonomousCollectorApp, snapshot_to_dict  # noqa: E402
from core.input_ctrl import SUPPORTED_INPUT_BACKENDS  # noqa: E402
from core.task import TaskState, TaskTelemetrySnapshot  # noqa: E402
from core.mapping.region import resolve_region_dir
from core.vision import (  # noqa: E402
    OpenWorldVideoLearner,
    VideoLearningConfig,
    discover_videos_in_dir,
)


def is_windows_admin() -> bool:
    """检查当前进程在 Windows 上是否以管理员权限运行（非 Windows 返回 True）。"""
    if sys.platform != 'win32':
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def check_live_admin_preflight(
    *,
    dry_run: bool,
    probe_live: bool,
    assist_mode: bool,
    platform: Optional[str] = None,
    is_admin_fn: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    """实机键鼠输入启动前检测非管理员权限并返回 UIPI 风险提示（无需提权场景返回 None）。"""
    eff_platform = sys.platform if platform is None else platform
    if dry_run or probe_live or assist_mode or eff_platform != 'win32':
        return None
    checker = is_admin_fn or is_windows_admin
    if checker():
        return None
    return (
        '[权限提示] 当前终端未以管理员权限运行。若《无限暖暖》游戏以管理员权限启动，'
        'Windows UIPI 会静默拦截 SendInput 键鼠输入；建议使用管理员终端运行，'
        '或通过 make_shortcut.py --run-as-admin 创建提权快捷方式。'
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


def parse_regions_spec(spec: str) -> List[str]:
    """解析逗号分隔的多区域候选列表（去空、去重并保持顺序）。"""
    seen: set[str] = set()
    out: List[str] = []
    for raw_item in (spec or '').split(','):
        rid = raw_item.strip()
        if rid and rid not in seen:
            seen.add(rid)
            out.append(rid)
    return out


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
        help='独立底图资产目录，默认使用 --maps-root 下的区域同名目录（含 _manifest.json / _map-frame.png / _stations.json）',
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
        default=None,
        help='资源点 JSON。--check-maps 只校验显式传入的文件，其他模式默认 data/learned_world.json',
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
        help='可选：显式指定活动区域 ID（默认留空，自动选择目标材料节点最多的区域）',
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
    parser.add_argument('--max-ticks', type=int, default=0, help='最大运行步数（0 表示不限制，dry-run 默认 200）')
    parser.add_argument('--max-duration', type=float, default=1800.0, help='最大运行时长（秒）')
    parser.add_argument('--dt', type=float, default=0.1, help='单步时间步长（秒）')
    parser.add_argument('--telemetry', type=str, default='', help='遥测快照 JSON 输出路径')
    parser.add_argument('--control-inbox', type=str, default='', help='控制台指令信箱路径')
    offline = parser.add_mutually_exclusive_group()
    offline.add_argument('--check-maps', action='store_true', help='只读校验 --maps-root 下的区域，打印 JSON 后退出')
    offline.add_argument('--offline-preview', type=Path, metavar='FILE.html',
                         help='用内置样本导出独立预览页后退出，不打开数据库')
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
    configure_utf8_streams()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.offline_preview is not None:
        from console.offline_preview import export_preview
        try:
            print(export_preview(args.offline_preview))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0

    if args.check_maps:
        from core.mapping.audit import audit_maps
        points = Path(args.learned_json) if args.learned_json else None
        report = audit_maps(Path(args.maps_root), points, fallback=args.region.strip() or 'wishfield')
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report['ok'] else 2

    if args.learn_only:
        if not (args.learn_video or args.videos or args.video_dir):
            parser.error('--learn-only 需要指定视频或视频目录')
        if args.probe_live or args.focus_game:
            parser.error('--learn-only 不能与实机探测或聚焦窗口同时使用')
    dry_run = bool(args.dry_run or args.learn_only)
    if not dry_run and sys.platform != 'win32':
        parser.error('实机导航仅支持 Windows，请使用 --dry-run 或 --learn-only')
    probe_live = bool(args.probe_live)
    if (args.dry_run or probe_live) and args.db == 'data/nav.db':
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
    learned_path = 'data/learned_world.json' if args.learned_json is None else args.learned_json
    learned_json = Path(learned_path) if learned_path else None
    preferred_mats: tuple[str, ...] = ()
    if not args.learn_only and not probe_live:
        try:
            preferred_mats = tuple(parse_goal_spec(args.goal).keys())
        except ValueError:
            preferred_mats = ()

    if not dry_run and not args.assist_mode and 'starlight_pursuit' in preferred_mats:
        parser.error('请使用 start_flow.py 的 pursuit 标定配置启动星光追寻')
    explicit_region = str(args.region or '').strip()
    requested_regions = parse_regions_spec(args.regions)
    allowed_regions = set(requested_regions) if requested_regions else None
    maps_root_path = Path(args.maps_root or 'maps')
    is_sim_resolve = bool(args.dry_run and not (args.learn_video or args.videos or args.video_dir))
    if explicit_region or args.map_dir:
        try:
            map_dir = resolve_region_dir(
                explicit_region or 'wishfield',
                maps_root_path,
                Path(args.map_dir) if args.map_dir else None,
                simulation=is_sim_resolve,
            )
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        initial_region_id = explicit_region or 'wishfield'
    elif requested_regions:
        valid_req_dir: Optional[Path] = None
        valid_req_rid: str = ''
        last_exc: Optional[Exception] = None
        for rid in requested_regions:
            try:
                resolved = resolve_region_dir(rid, maps_root_path, simulation=is_sim_resolve)
                if valid_req_dir is None:
                    valid_req_dir = resolved
                    valid_req_rid = rid
            except (ValueError, OSError) as exc:
                last_exc = exc
        if valid_req_dir is None:
            parser.error(
                str(last_exc)
                if last_exc is not None
                else f'未在 {maps_root_path} 中找到 --regions 指定的任何有效区域: {requested_regions}'
            )
        map_dir = valid_req_dir
        initial_region_id = valid_req_rid
    elif is_sim_resolve:
        try:
            map_dir = resolve_region_dir(
                'wishfield',
                maps_root_path,
                None,
                simulation=True,
            )
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        initial_region_id = 'wishfield'
    else:
        # 未显式指定 --region / --map-dir 的实机或录像模式：跳过占位 wishfield 预校验，
        # 优先选取 maps_root 下首个有效实机底图目录，由 AutonomousCollectorApp 自动择优最终区域
        valid_live_dir: Optional[Path] = None
        valid_live_rid: str = ''
        if maps_root_path.is_dir():
            for child in sorted(maps_root_path.iterdir(), key=lambda p: p.name):
                if not child.is_dir() or child.name == 'raw':
                    continue
                if not ((child / '_manifest.json').is_file() and (child / '_map-frame.png').is_file()):
                    continue
                try:
                    valid_live_dir = resolve_region_dir(child.name, maps_root_path, simulation=False)
                    valid_live_rid = child.name
                    break
                except (ValueError, OSError):
                    continue
        if valid_live_dir is None:
            parser.error(
                f'底图目录 {maps_root_path} 中未找到可用于实机的有效区域底图，请准备独立底图或显式指定 --region'
            )
        map_dir = valid_live_dir
        initial_region_id = valid_live_rid
    cfg = AppRuntimeConfig(
        db_path=db_path,
        map_dir=map_dir,
        maps_root=Path(args.maps_root) if args.maps_root else None,
        profiles_path=Path(args.profiles) if args.profiles else None,
        learned_world_json=learned_json,
        region_id=initial_region_id,
        auto_select_region=(not explicit_region),
        allowed_regions=tuple(requested_regions) if requested_regions else None,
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

    admin_warn = check_live_admin_preflight(
        dry_run=dry_run,
        probe_live=probe_live,
        assist_mode=bool(args.assist_mode),
    )
    if admin_warn:
        print(admin_warn, file=sys.stderr, flush=True)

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
                active_rid = app.active_region_id
                vision = app.learning_vision()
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

        start_ts = 0.0 if dry_run else None
        start_kwargs = {
            'target_counts': target_counts,
            'now_ts': start_ts,
            'allow_teleport': False,
        }
        if allowed_regions is not None:
            start_kwargs['allowed_regions'] = allowed_regions
        try:
            app.start_collection(**start_kwargs)
        except ValueError as exc:
            print(f'启动前预检失败：{exc}', file=sys.stderr, flush=True)
            return 2
        max_ticks = int(args.max_ticks) if int(args.max_ticks) > 0 else (200 if dry_run else 1000000)
        dt = max(0.01, float(args.dt))
        last_snap = app.engine._snapshot(0.0 if dry_run else time.time())
        last_hb_wall = time.monotonic() - 1.0

        for _ in range(max_ticks):
            tick_start = time.monotonic()
            last_snap = app.tick(dt_sec=dt)
            now_wall = time.monotonic()
            if not dry_run and (now_wall - last_hb_wall) >= 1.0:
                print(format_heartbeat_line(last_snap), file=sys.stderr, flush=True)
                last_hb_wall = now_wall
            if last_snap.state in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                break
            if not dry_run:
                remaining = max(0.0, dt - (time.monotonic() - tick_start))
                if remaining > 0.0:
                    app.safety_guard.estop_event.wait(remaining)

        summary = snapshot_to_dict(
            last_snap,
            dry_run=dry_run,
            is_stopped=app.safety_guard.is_stopped,
            stop_reason=app.safety_guard.stop_reason,
            window_found=app.has_game_window(),
            seed_stats=app.seed_stats,
        )
        if app.trace_file_path is not None:
            summary['trace_file'] = str(app.trace_file_path.resolve())
            summary['trace_truncated'] = app.trace_truncated
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
