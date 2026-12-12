"""独立导航桌面入口。Tk 仅在主线程运行，导航线程负责释放资源。"""
import os
import sys
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread

from core.app import AppRuntimeConfig, AutonomousCollectorApp
from core.task import TaskState
from start_nav import format_heartbeat_line, parse_goal_spec

MODES = ('朝夕心愿', '星光追寻', '自动采集')
DEMO = '离线模拟'


def run_session(goal, mode, trace, stop, messages):
    """运行一次任务。关闭窗口和点击停止都走引擎的受控停止流程。"""
    try:
        if mode not in (DEMO, MODES[2]):
            raise ValueError('请选择运行模式')
        targets = parse_goal_spec(goal)
        dry = mode == DEMO
        if not dry and sys.platform != 'win32':
            raise RuntimeError('实机模式需要 Windows')
        config = AppRuntimeConfig(
            dry_run=dry,
            db_path=Path(':memory:') if dry else Path('data/nav.db'),
            learned_world_json=Path('examples/offline_world.json') if dry else Path('data/learned_world.json'),
            auto_select_region=True, preferred_materials=tuple(targets),
            enable_hotkey_monitor=not dry, trace_movement=trace,
            telemetry_path=None if dry else Path('cache/nav_runtime_telemetry.json'),
            control_inbox_path=None,
        )
        with AutonomousCollectorApp(config) as app:
            if not app.has_game_window():
                raise RuntimeError('未找到游戏窗口，请登录并保持游戏在前台')
            snap = app.start_collection(targets)
            ticks = 0
            while snap.state not in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                if stop.is_set() or (dry and ticks >= 200):
                    snap = app.request_stop('USER_STOP' if stop.is_set() else 'DRY_RUN_LIMIT')
                    break
                snap = app.tick(dt_sec=0.1)
                ticks += 1
                if ticks % 5 == 1:
                    messages.put(format_heartbeat_line(snap))
                if not dry:
                    stop.wait(0.1)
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


def main():
    import tkinter as tk
    import webbrowser
    from tkinter import ttk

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
    tabs.add(panel, text='星海导航')
    tabs.add(DailyPanel(tabs), text='朝夕心愿')
    root.bind('<Control-Tab>', lambda _: panel.switch(1 - tabs.index('current')))
    status = panel.status

    def select_mode(event):
        panel.switch(0)
        panel.choose(int(event.keysym[-1])-1)
        return 'break'

    for key in ('F1', 'F2', 'F3'):
        root.bind('<' + key + '>', select_mode)

    messages = SimpleQueue()
    stop = Event()
    closing = False

    def poll():
        try:
            while True:
                message = messages.get_nowait()
                if message is None:
                    if closing:
                        root.destroy()
                    else:
                        panel.set_running(False)
                    return
                status.set(message)
        except Empty:
            root.after(100, poll)

    def launch():
        if panel.running or (not panel.settings and panel.mode.get() != 2):
            return
        mode = DEMO if panel.settings else MODES[2]
        goal = 'starlight_pursuit=2' if panel.settings else panel.goal.get()
        stop.clear()
        panel.set_running(True)
        status.set('正在加载地图和采集点…')
        Thread(target=run_session, args=(goal, mode, panel.trace.get(), stop, messages)).start()
        poll()

    def close():
        nonlocal closing
        if panel.running:
            closing = True
            stop.set()
            status.set('正在停止并释放按键…')
        else:
            root.destroy()

    guide_file = Path(__file__).resolve().parent / 'routes' / 'starlight_pursuit.html'
    panel.guide.configure(command=lambda: webbrowser.open(guide_file.as_uri()))
    for key, button in panel.routes.items():
        button.configure(command=lambda route=key: webbrowser.open(f'{guide_file.as_uri()}#{route}'))
    panel.cancel.configure(command=stop.set)
    panel.start.configure(command=launch)
    root.protocol('WM_DELETE_WINDOW', close)
    root.mainloop()


if __name__ == '__main__':
    main()
