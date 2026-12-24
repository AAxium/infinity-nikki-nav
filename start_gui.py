"""独立导航桌面入口。Tk 仅在主线程运行，导航线程负责释放资源。"""
import argparse
import ctypes
from dataclasses import dataclass
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from typing import Mapping, Sequence

from core.app import AppRuntimeConfig, AutonomousCollectorApp
from core.mapping.region import resolve_region_dir
from core.task import TaskState
from start_nav import format_heartbeat_line, parse_goal_spec

MODES = ('朝夕心愿', '星光追寻', '自动采集')
DEMO = '离线模拟'


def is_windows_admin() -> bool:
    """检查当前进程是否以 Windows 管理员权限运行（非 Windows 平台视为无需提权）。"""
    if sys.platform != 'win32':
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


@dataclass(frozen=True)
class LivePreflightResult:
    """实机采集启动前自检结果（严格只读，绝不静默创建空数据库）。"""

    ok: bool
    region_id: str | None = None
    map_dir: Path | None = None
    source: str = ''
    total_nodes: int = 0
    region_nodes: int = 0
    matching_material_nodes: int = 0
    message: str = ''
    region_counts: tuple[tuple[str, int], ...] = ()
    material_counts: tuple[tuple[str, int], ...] = ()
    is_admin: bool = True
    admin_warning: str = ''
    assist_mode: bool = False


def _inspect_live_nodes(
    db_path: Path,
    learned_world_json: Path | None,
) -> tuple[str, dict[str, int], dict[str, dict[str, int]], str]:
    """只读检查 nav.db 与 learned_world.json 中的可用资源点，严禁创建空数据库文件。"""
    region_totals: dict[str, int] = {}
    region_materials: dict[str, dict[str, int]] = {}

    if db_path.is_file() and db_path.stat().st_size > 0:
        conn = None
        try:
            conn = sqlite3.connect(f'{db_path.resolve().as_uri()}?mode=ro', uri=True)
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='resource_nodes'"
            ).fetchone()
            if has_table:
                rows = conn.execute(
                    'SELECT region_id, material_type, COUNT(*) '
                    'FROM resource_nodes GROUP BY region_id, material_type'
                ).fetchall()
                for rid_raw, mat_raw, count in rows:
                    cnt = int(count)
                    if cnt <= 0:
                        continue
                    rid = str(rid_raw or '').strip()
                    mat = str(mat_raw or '').strip()
                    region_totals[rid] = region_totals.get(rid, 0) + cnt
                    mat_counts = region_materials.setdefault(rid, {})
                    mat_counts[mat] = mat_counts.get(mat, 0) + cnt
        except sqlite3.Error as exc:
            return (
                '',
                {},
                {},
                f'实机资源库无法读取（{db_path}：{exc}），已中止启动。请检查数据库或切换“设置”使用离线模拟。',
            )
        finally:
            if conn is not None:
                conn.close()
        if sum(region_totals.values()) > 0:
            return 'db', region_totals, region_materials, ''

    if learned_world_json is not None and learned_world_json.is_file():
        try:
            raw = json.loads(learned_world_json.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError) as exc:
            return (
                '',
                {},
                {},
                f'学习数据文件无法读取（{learned_world_json}：{exc}），已中止启动。请重新学习或切换“设置”使用离线模拟。',
            )
        items = raw.get('resources') if isinstance(raw, dict) else None
        fallback_rid = str(raw.get('region_id') or '').strip() if isinstance(raw, dict) else ''
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                node_id = str(item.get('node_id') or '').strip()
                mat = str(item.get('material_type') or '').strip()
                if not node_id or not mat:
                    continue
                rid = str(item.get('region_id') or fallback_rid).strip()
                region_totals[rid] = region_totals.get(rid, 0) + 1
                mat_counts = region_materials.setdefault(rid, {})
                mat_counts[mat] = mat_counts.get(mat, 0) + 1
        if sum(region_totals.values()) > 0:
            return 'learned_world_json', region_totals, region_materials, ''

    has_any_file = db_path.is_file() or (learned_world_json is not None and learned_world_json.is_file())
    if not has_any_file:
        return (
            '',
            {},
            {},
            '未检测到实机资源库（缺少 data/nav.db 与 data/learned_world.json）。'
            '请先同步或学习采集点，或点击右上角“设置”使用离线模拟。',
        )
    return (
        '',
        {},
        {},
        '实机资源库暂无采集点（0 个节点），无法启动实机采集。'
        '请先导入或学习采集点，或点击右上角“设置”使用离线模拟。',
    )


def summarize_live_db_status(
    *,
    db_path: Path = Path('data/nav.db'),
    learned_world_json: Path | None = Path('data/learned_world.json'),
) -> str:
    """只读汇总本地资源库的材料与区域点数，供 GUI 状态栏展示。"""
    source, region_totals, region_materials, error_msg = _inspect_live_nodes(
        Path(db_path),
        Path(learned_world_json) if learned_world_json is not None else None,
    )
    if error_msg or not source:
        return ''
    total = sum(region_totals.values())
    mat_totals: dict[str, int] = {}
    for mat_map in region_materials.values():
        for mat, cnt in mat_map.items():
            mat_totals[mat] = mat_totals.get(mat, 0) + cnt
    mat_part = ', '.join(
        f'{mat}={cnt}' for mat, cnt in sorted(mat_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
    )
    reg_part = ', '.join(
        f'{rid}:{cnt}' for rid, cnt in sorted(region_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    )
    return f'库内 {total} 点（材料：{mat_part}；区域：{reg_part}）'


def preflight_live_collection(
    targets: Mapping[str, int] | Sequence[str] | None = None,
    *,
    db_path: Path = Path('data/nav.db'),
    learned_world_json: Path | None = Path('data/learned_world.json'),
    maps_root: Path = Path('maps'),
    region_id: str | None = None,
    assist_mode: bool = False,
) -> LivePreflightResult:
    """实机自动采集前自检：校验资源点、非占位底图、区域/材料点数与 Windows UIPI 权限提示。"""
    if isinstance(targets, Mapping):
        preferred = tuple(str(k).strip() for k in targets.keys() if str(k).strip())
    elif targets:
        preferred = tuple(str(k).strip() for k in targets if str(k).strip())
    else:
        preferred = ()

    assist_flag = bool(assist_mode)
    admin_ok = is_windows_admin()
    admin_warning = (
        ''
        if assist_flag or admin_ok
        else '提示：当前非管理员权限，若游戏以管理员运行键鼠可能被 UIPI 拦截（只读领航模式不受影响）'
    )

    db_file = Path(db_path)
    learned_file = Path(learned_world_json) if learned_world_json is not None else None
    source, region_totals, region_materials, error_msg = _inspect_live_nodes(db_file, learned_file)
    if error_msg:
        return LivePreflightResult(
            ok=False,
            message=error_msg,
            is_admin=admin_ok,
            admin_warning=admin_warning,
            assist_mode=assist_flag,
        )

    total_nodes = sum(region_totals.values())
    region_counts = tuple(
        sorted(((rid, cnt) for rid, cnt in region_totals.items() if rid and cnt > 0), key=lambda kv: (-kv[1], kv[0]))
    )
    mat_totals: dict[str, int] = {}
    for mat_map in region_materials.values():
        for mat, cnt in mat_map.items():
            mat_totals[mat] = mat_totals.get(mat, 0) + cnt
    material_counts = tuple(sorted(mat_totals.items(), key=lambda kv: (-kv[1], kv[0])))

    maps_dir = Path(maps_root)
    if not maps_dir.is_dir():
        return LivePreflightResult(
            ok=False,
            source=source,
            total_nodes=total_nodes,
            message=f'未找到区域底图目录（{maps_dir}），无法启动实机采集。请先准备底图或切换离线模拟。',
            region_counts=region_counts,
            material_counts=material_counts,
            is_admin=admin_ok,
            admin_warning=admin_warning,
            assist_mode=assist_flag,
        )

    def _material_hits(rid: str) -> int:
        if not preferred:
            return region_totals.get(rid, 0)
        mat_map = region_materials.get(rid, {})
        return sum(mat_map.get(mat, 0) for mat in preferred)

    def _build_ok_message(rid: str, reg_nodes: int, mat_nodes: int) -> str:
        mode_tag = '只读领航' if assist_flag else '实机'
        mat_summary = ', '.join(f'{mat}={cnt}' for mat, cnt in material_counts[:4])
        reg_summary = ', '.join(f'{r}:{c}' for r, c in region_counts[:3])
        msg = f'{mode_tag}自检通过：区域 {rid}（本区 {reg_nodes} 个采集点，库内共 {total_nodes} 个'
        if mat_summary:
            msg += f'；材料：{mat_summary}'
        if reg_summary:
            msg += f'；区域：{reg_summary}'
        msg += '）'
        if preferred and mat_nodes == 0:
            avail_hint = f'（可用材料：{mat_summary}）' if mat_summary else ''
            assist_tip = (
                '；可开启只读领航模式使用 starlight_pursuit 点位'
                if (not assist_flag and 'starlight_pursuit' in mat_totals)
                else ''
            )
            msg += f'；提示：当前库内尚无 {", ".join(preferred)} 点位{avail_hint}{assist_tip}'
        if admin_warning:
            msg += f'；{admin_warning}'
        return msg

    if region_id and region_id != 'auto':
        try:
            resolved_dir = resolve_region_dir(region_id, maps_dir, simulation=False)
        except (ValueError, OSError) as exc:
            return LivePreflightResult(
                ok=False,
                source=source,
                total_nodes=total_nodes,
                message=f'实机区域自检未通过：{exc}。请先准备有效非占位底图或切换离线模拟。',
                region_counts=region_counts,
                material_counts=material_counts,
                is_admin=admin_ok,
                admin_warning=admin_warning,
                assist_mode=assist_flag,
            )
        reg_nodes = region_totals.get(region_id, 0)
        mat_nodes = _material_hits(region_id)
        return LivePreflightResult(
            ok=True,
            region_id=region_id,
            map_dir=resolved_dir,
            source=source,
            total_nodes=total_nodes,
            region_nodes=reg_nodes,
            matching_material_nodes=mat_nodes,
            message=_build_ok_message(region_id, reg_nodes, mat_nodes),
            region_counts=region_counts,
            material_counts=material_counts,
            is_admin=admin_ok,
            admin_warning=admin_warning,
            assist_mode=assist_flag,
        )

    ranked_candidates = sorted(
        (rid for rid, cnt in region_totals.items() if rid and cnt > 0),
        key=lambda rid: (-_material_hits(rid), -region_totals.get(rid, 0), rid),
    )
    rejected: list[tuple[str, str]] = []
    for candidate in ranked_candidates:
        try:
            resolved_dir = resolve_region_dir(candidate, maps_dir, maps_dir / candidate, simulation=False)
        except (ValueError, OSError) as exc:
            rejected.append((candidate, str(exc)))
            continue
        reg_nodes = region_totals.get(candidate, 0)
        mat_nodes = _material_hits(candidate)
        return LivePreflightResult(
            ok=True,
            region_id=candidate,
            map_dir=resolved_dir,
            source=source,
            total_nodes=total_nodes,
            region_nodes=reg_nodes,
            matching_material_nodes=mat_nodes,
            message=_build_ok_message(candidate, reg_nodes, mat_nodes),
            region_counts=region_counts,
            material_counts=material_counts,
            is_admin=admin_ok,
            admin_warning=admin_warning,
            assist_mode=assist_flag,
        )

    detail = '；'.join(f'{rid}：{reason}' for rid, reason in rejected[:3])
    if detail:
        msg = (
            f'实机自检未通过：资源库中的区域均无可用非占位底图（{detail}）。'
            '请同步有效区域底图，或点击右上角“设置”使用离线模拟。'
        )
    else:
        msg = (
            '实机自检未通过：未找到带有效区域标识的采集点。'
            '请先同步或学习区域数据，或点击右上角“设置”使用离线模拟。'
        )
    return LivePreflightResult(
        ok=False,
        source=source,
        total_nodes=total_nodes,
        message=msg,
        region_counts=region_counts,
        material_counts=material_counts,
        is_admin=admin_ok,
        admin_warning=admin_warning,
        assist_mode=assist_flag,
    )


def run_session(
    goal,
    mode,
    trace,
    stop,
    messages,
    *,
    db_path: Path = Path('data/nav.db'),
    learned_world_json: Path | None = Path('data/learned_world.json'),
    maps_root: Path = Path('maps'),
    region_id: str | None = None,
    assist_mode: bool = False,
):
    """运行一次任务。关闭窗口和点击停止都走引擎的受控停止流程。"""
    try:
        if mode not in (DEMO, MODES[2]):
            raise ValueError('请选择运行模式')
        targets = parse_goal_spec(goal)
        dry = mode == DEMO
        if not dry and sys.platform != 'win32':
            raise RuntimeError('实机模式需要 Windows')
        if dry:
            if stop.is_set():
                messages.put(f'【{mode}】已取消\nUSER_STOP')
                return
            config = AppRuntimeConfig(
                dry_run=True,
                db_path=Path(':memory:'),
                learned_world_json=Path('examples/offline_world.json'),
                auto_select_region=True,
                preferred_materials=tuple(targets),
                enable_hotkey_monitor=False,
                trace_movement=trace,
                telemetry_path=None,
                control_inbox_path=None,
            )
        else:
            if stop.is_set():
                messages.put(f'【{mode}】已取消\nUSER_STOP')
                return
            live_db = Path(db_path)
            live_learned = Path(learned_world_json) if learned_world_json is not None else None
            live_maps = Path(maps_root)
            assist_flag = bool(assist_mode)
            preflight = preflight_live_collection(
                targets,
                db_path=live_db,
                learned_world_json=live_learned,
                maps_root=live_maps,
                region_id=region_id,
                assist_mode=assist_flag,
            )
            if not preflight.ok:
                messages.put(preflight.message)
                return
            if stop.is_set():
                messages.put(f'【{mode}】已取消\nUSER_STOP')
                return
            messages.put(preflight.message)
            assert preflight.region_id is not None and preflight.map_dir is not None
            config = AppRuntimeConfig(
                dry_run=False,
                db_path=live_db,
                map_dir=preflight.map_dir,
                maps_root=live_maps,
                learned_world_json=live_learned if (live_learned is not None and live_learned.is_file()) else None,
                region_id=preflight.region_id,
                auto_select_region=False,
                preferred_materials=tuple(targets),
                enable_hotkey_monitor=True,
                assist_mode=assist_flag,
                trace_movement=trace,
                telemetry_path=Path('cache/nav_runtime_telemetry.json'),
                control_inbox_path=None,
            )
        with AutonomousCollectorApp(config) as app:
            if stop.is_set():
                messages.put(f'【{mode}】已停止\nUSER_STOP')
                return
            if not app.has_game_window():
                raise RuntimeError('未找到游戏窗口，请登录并保持游戏在前台')
            snap = app.start_collection(targets)
            ticks = 0
            target_dt = 0.1
            last_tick_mono = time.monotonic()
            while snap.state not in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                if stop.is_set() or (dry and ticks >= 200):
                    snap = app.request_stop('USER_STOP' if stop.is_set() else 'DRY_RUN_LIMIT')
                    break
                if dry:
                    snap = app.tick(dt_sec=target_dt)
                else:
                    tick_start = time.monotonic()
                    actual_dt = max(1e-3, min(1.0, tick_start - last_tick_mono)) if ticks > 0 else target_dt
                    last_tick_mono = tick_start
                    snap = app.tick(dt_sec=actual_dt)
                ticks += 1
                if ticks % 5 == 1:
                    messages.put(format_heartbeat_line(snap))
                if not dry:
                    elapsed = time.monotonic() - tick_start
                    remaining = max(0.0, target_dt - elapsed)
                    if remaining > 0.0:
                        stop.wait(remaining)
            result = format_heartbeat_line(snap) + '\n' + snap.exit_reason
            if app.trace_file_path:
                result += f'\n轨迹文件  {app.trace_file_path}'
                if app.trace_truncated:
                    result += '（达到大小上限）'
        messages.put(f'【{mode}】{result}')
    except Exception as exc:  # noqa: BLE001 - 后台线程须把异常转交给主窗口
        messages.put(f'运行失败  {exc}')
    finally:
        messages.put(None)


def run_pursuit_session(profile, stop, messages, mode):
    label = {'prepare': '预选', 'route': '路线', 'trial': '试跑', 'ridge': '落石谷连跑', 'cave': '洞窟跟跑',
             'record': '录制', 'sections': '分段补跑'}[mode]
    try:
        from core.input_ctrl import GameWindowLocator, Win32BitBltCapture
        from core.safety import SafetyGuard
        from start_flow import Live
        from tasks.pursuit import pursue
        from tasks.pursuit_trial import TrialViews, run_trial
        from tasks.visual_flow import load_profile

        if mode == 'cave':
            from tasks.pursuit_cave import CaveProgress, follow
            from tasks.pursuit_cave_landmarks import CaveLandmarks, TEMPLATES
            cave = CaveProgress.load()
            landmarks = None
            if TEMPLATES.is_file():
                try:
                    landmarks = CaveLandmarks.load()
                except (OSError, KeyError, ValueError) as exc:
                    messages.put(f'洞窟地标读取失败，继续按计数跟跑  {exc}')
        elif mode in ('trial', 'ridge'):
            views = TrialViews.load()
        elif mode != 'record':
            config, markers = load_profile(profile)
            if (config.get('draft') or config.get('simulation') or 'pursuit' not in config
                    or 'daily' in config or 'route' in config):
                raise ValueError('请使用实机追寻标定文件')
            if ('sections' in config['pursuit']) != (mode == 'sections'):
                raise ValueError('挑战内配置请选“分段补跑”，追寻卡配置请选“执行标定路线”')
        if sys.platform != 'win32':
            raise RuntimeError('实机模式需要 Windows')
        with SafetyGuard() as guard, Win32BitBltCapture(GameWindowLocator(), require_foreground=True) as capture:
            if stop.wait(5) or guard.is_stopped:
                raise RuntimeError('已停止')
            if mode == 'cave':
                follow(cave, capture, guard, stop, messages.put, landmarks=landmarks)
                return
            if mode == 'record':
                from tools.record_pursuit import record
                area, region, seconds, hz = (*profile, 5) if len(profile) == 3 else profile
                dest = Path('cache/pursuit-recordings') / f'{area}-{time.time_ns()}'
                record(dest, capture, guard, area, region, seconds, stop, messages.put, hz=hz)
                return
            device = Live(capture, guard, stop)
            if mode == 'ridge':
                run_trial(views, device, messages.put, ridge=True)
                return
            if mode == 'trial':
                run_trial(views, device, messages.put)
                return
            execute_route = mode in ('route', 'sections')
            card, abilities = pursue(config, markers, device, messages.put, prepare_only=not execute_route, require_run=execute_route)
            if execute_route:
                messages.put(f'{card} · 已验证拾取与完成画面')
                return
            result = '已装备' + abilities[0] if abilities else '暂无已确认的能力需求，未切换'
            if len(abilities) > 1:
                result += '，后续需手动切换' + ' → '.join(abilities[1:])
            messages.put(f'{card} · {result}')
    except Exception as exc:  # noqa: BLE001
        messages.put(f'{label}停止  {exc}')
    finally:
        messages.put(None)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='星海导航独立桌面入口')
    parser.add_argument('--offline-preview', action='store_true', help='只打开本机离线预览，不启动 Tk 或任务引擎')
    parser.add_argument(
        '--assist-mode',
        action='store_true',
        help='默认开启只读视觉领航模式（零键鼠注入，可直接搭配 starlight_pursuit 点位）',
    )
    return parser


def main(argv: Sequence[str] | None = None, *, assist_mode: bool = False):
    parser = build_arg_parser()
    parsed = parser.parse_args(list(argv) if argv is not None else [])
    initial_assist = bool(assist_mode or parsed.assist_mode)
    headless = sys.platform.startswith('linux') and not os.environ.get('DISPLAY')
    if parsed.offline_preview or (headless and not initial_assist):
        from console.offline_preview import open_preview
        from core.cli_encoding import configure_utf8_streams
        configure_utf8_streams()
        if not parsed.offline_preview:
            print('当前 Linux 会话没有图形显示器，使用本地离线预览。', file=sys.stderr)
        try:
            print(open_preview())
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return

    import tkinter as tk
    import webbrowser
    from tkinter import filedialog, ttk

    from console.daily import DailyPanel

    os.chdir(Path(__file__).resolve().parent)
    root = tk.Tk()
    root.title('星海导航')
    from console.visual import Navigation, theme
    theme(root)
    root.minsize(920, 590)
    root.geometry(f'{min(1160,root.winfo_screenwidth()-50)}x{min(720,root.winfo_screenheight()-70)}')
    tabs = ttk.Notebook(root)
    tabs.pack(fill='both', expand=True)
    panel = Navigation(tabs, MODES)
    panel.assist_mode = tk.BooleanVar(panel, value=initial_assist)
    panel.assist_box = ttk.Checkbutton(
        panel,
        variable=panel.assist_mode,
        text='  只读领航（零输入）',
        cursor='hand2',
    )
    tabs.add(panel, text='星海导航')
    tabs.add(DailyPanel(tabs), text='朝夕心愿')
    root.bind('<Control-Tab>', lambda _: panel.switch(1 - tabs.index('current')))
    status = panel.status

    assist_sync_job = None

    def sync_assist_widget(*_):
        nonlocal assist_sync_job
        assist_sync_job = None
        if not panel.winfo_exists():
            return
        panel.assist_box.configure(state='disabled' if panel.running else 'normal')
        if not panel.settings and panel.mode.get() == 2 and hasattr(panel, 'origin'):
            s = getattr(panel, 's', 1.0)
            ox, oy = panel.origin
            panel.assist_box.place(
                x=round((ox + 830) * s),
                y=round((oy + 433) * s),
                width=round(256 * s),
                height=round(36 * s),
            )
        else:
            panel.assist_box.place_forget()

    def schedule_assist_sync(*_):
        nonlocal assist_sync_job
        if not panel.winfo_exists():
            return
        if assist_sync_job is not None:
            try:
                panel.after_cancel(assist_sync_job)
            except tk.TclError:
                pass
        assist_sync_job = panel.after_idle(sync_assist_widget)

    def cancel_assist_sync(event):
        nonlocal assist_sync_job
        if event.widget is panel and assist_sync_job is not None:
            try:
                panel.after_cancel(assist_sync_job)
            except tk.TclError:
                pass
            assist_sync_job = None

    def on_assist_toggle(*_):
        if panel.running or panel.settings or panel.mode.get() != 2:
            return
        db_summary = summarize_live_db_status()
        suffix = f' · {db_summary}' if db_summary else ''
        if panel.assist_mode.get():
            status.set(f'只读领航模式：零键鼠注入，可直接使用 starlight_pursuit 点位{suffix}')
        else:
            status.set(panel.hints[2] + suffix)

    panel.assist_mode.trace_add('write', on_assist_toggle)
    panel.mode.trace_add('write', schedule_assist_sync)
    panel.bind('<Configure>', schedule_assist_sync, add='+')
    panel.bind('<Destroy>', cancel_assist_sync, add='+')

    _orig_toggle_settings = panel.toggle_settings

    def _wrapped_toggle_settings():
        _orig_toggle_settings()
        sync_assist_widget()

    panel.toggle_settings = _wrapped_toggle_settings
    panel.options.configure(command=_wrapped_toggle_settings)

    _orig_set_running = panel.set_running

    def _wrapped_set_running(running):
        _orig_set_running(running)
        sync_assist_widget()

    panel.set_running = _wrapped_set_running

    def select_mode(event):
        return panel.activate_mode(int(event.keysym[-1]) - 1)

    for key in ('F1', 'F2', 'F3'):
        root.bind('<' + key + '>', select_mode)

    messages = SimpleQueue()
    stop = Event()
    closing = False
    poll_job = None

    def cancel_poll(*_):
        nonlocal poll_job
        if poll_job is not None:
            try:
                root.after_cancel(poll_job)
            except tk.TclError:
                pass
            poll_job = None

    def poll():
        nonlocal poll_job
        poll_job = None
        if not root.winfo_exists():
            return
        latest = None
        finished = False
        try:
            while True:
                message = messages.get_nowait()
                if message is None:
                    finished = True
                    break
                latest = message
        except Empty:
            pass
        if latest is not None:
            status.set(latest)
        if finished:
            if closing:
                root.destroy()
            else:
                panel.set_running(False)
            return
        poll_job = root.after(100, poll)

    def request_cancel():
        if not panel.running:
            return
        stop.set()
        panel.cancel.configure(state='disabled')
        status.set('正在停止并释放按键…')

    def launch():
        if panel.running or (not panel.settings and panel.mode.get() != 2):
            return
        preflight = None
        assist_enabled = bool(panel.assist_mode.get()) and not panel.settings
        if not panel.settings:
            try:
                targets = parse_goal_spec(panel.goal.get())
            except ValueError as exc:
                status.set(str(exc))
                return
            if 'starlight_pursuit' in targets and not assist_enabled:
                if len(targets) != 1:
                    status.set('星光追寻请单独运行，不能与普通采集合并')
                    return
                panel.choose(1)
                status.set('请选“执行标定路线”，按追寻卡和拾取结果完成单条路线。')
                return
            preflight = preflight_live_collection(targets, assist_mode=assist_enabled)
            if not preflight.ok:
                status.set(preflight.message)
                return
        mode = DEMO if panel.settings else MODES[2]
        goal = 'starlight_pursuit=2' if panel.settings else panel.goal.get()
        stop.clear()
        panel.set_running(True)
        status.set(
            '正在加载地图和采集点…'
            if panel.settings or preflight is None
            else f'{preflight.message}\n正在加载地图和采集点…'
        )
        thread_kwargs = {'assist_mode': True} if assist_enabled else {}
        Thread(
            target=run_session,
            args=(goal, mode, panel.trace.get(), stop, messages),
            kwargs=thread_kwargs,
        ).start()
        cancel_poll()
        poll()

    def prepare(mode='prepare'):
        if panel.running or panel.settings or panel.mode.get() != 1:
            return
        profile = None
        if mode == 'record':
            from console.route_recording import RecordingDialog
            profile = RecordingDialog(root, title='星光追寻 · 只读录制').result
            if profile is None:
                return
            prompt = '5 秒内切回游戏并手动跑图，按 F12 / End 保存录制。'
        elif mode == 'sections':
            profile = filedialog.askopenfilename(title='选择已标定的分段补跑配置，将自动移动',
                                                 filetypes=[('JSON', '*.json')])
            if not profile:
                return
            prompt = '5 秒内切回挑战固定起点，将自动补跑。F12 / End 急停。'
        elif mode == 'cave':
            prompt = '5 秒内切回心愿洞窟，保持 0/40。只读跟跑，不发按键。F12 / End 停止。'
        elif mode == 'trial':
            prompt = '5 秒内切回追寻挑战，确认位置后自动移动。F12 / End 急停。'
        elif mode == 'ridge':
            prompt = '5 秒内切回落石谷高台，自动转向、前进和跳跃至六颗。F12 / End 急停。'
        else:
            title = '选择标定文件，5 秒后执行游戏路线' if mode == 'route' else '选择追寻标定文件，5 秒后预选能力'
            profile = filedialog.askopenfilename(title=title, filetypes=[('JSON', '*.json')])
            if not profile:
                return
            prompt = '请在 5 秒内切回游戏并显示追寻卡。F12 或 End 急停。'
        stop.clear()
        panel.set_running(True)
        status.set(prompt)
        Thread(target=run_pursuit_session, args=(profile, stop, messages, mode)).start()
        cancel_poll()
        poll()

    def close():
        nonlocal closing
        if panel.running:
            closing = True
            request_cancel()
        else:
            cancel_poll()
            root.destroy()

    guide_file = Path(__file__).resolve().parent / 'routes' / 'starlight_pursuit.html'
    panel.guide.configure(command=lambda: webbrowser.open(f'{guide_file.as_uri()}#cave'))
    for key, button in panel.routes.items():
        button.configure(command=lambda route=key: webbrowser.open(f'{guide_file.as_uri()}#{route}'))
    panel.prepare.configure(command=prepare)
    panel.pursue.configure(command=lambda: prepare('route'))
    panel.trial_menu.add_command(label='已标定短段（自动移动）', command=lambda: prepare('trial'))
    panel.trial_menu.add_command(label='落石谷连跑（自动转向）', command=lambda: prepare('ridge'))
    panel.cave.configure(command=lambda: prepare('cave'))
    panel.record_route.configure(command=lambda: prepare('record'))
    panel.sections.configure(command=lambda: prepare('sections'))
    panel.cancel.configure(command=request_cancel)
    panel.start.configure(command=launch)
    root.bind('<Destroy>', lambda event: cancel_poll() if event.widget is root else None, add='+')
    root.protocol('WM_DELETE_WINDOW', close)
    root.mainloop()


if __name__ == '__main__':
    main(sys.argv[1:])
