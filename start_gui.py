"""独立导航桌面入口。Tk 仅在主线程运行，导航线程负责释放资源。"""
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
import os
import sys

from core.app import AppRuntimeConfig, AutonomousCollectorApp
from core.task import TaskState
from start_nav import format_heartbeat_line, parse_goal_spec

MODES = ('离线演练', '只读领航', '自动采集')


def run_session(goal, mode, trace, stop, messages):
    """运行一次任务。关闭窗口和点击停止都走引擎的受控停止流程。"""
    try:
        if mode not in MODES:
            raise ValueError('请选择运行模式')
        targets = parse_goal_spec(goal)
        dry = mode == MODES[0]
        if not dry and sys.platform != 'win32':
            raise RuntimeError('实机模式需要 Windows')
        config = AppRuntimeConfig(
            dry_run=dry, assist_mode=mode == MODES[1],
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
    except Exception as exc:
        messages.put(f'运行失败  {exc}')
    finally:
        messages.put(None)


def main():
    import webbrowser
    import tkinter as tk
    from tkinter import ttk
    from console.daily import DailyPanel

    os.chdir(Path(__file__).resolve().parent)
    root = tk.Tk()
    root.title('星海导航')
    tabs = ttk.Notebook(root)
    tabs.pack(fill='both', expand=True)
    panel = ttk.Frame(tabs, padding=24)
    tabs.add(panel, text='星海导航')
    tabs.add(DailyPanel(tabs), text='朝夕心愿')
    panel.columnconfigure(0, weight=1)
    ttk.Label(panel, text='星海导航', font=('Microsoft YaHei UI', 18, 'bold')).grid(sticky='w')
    ttk.Label(panel, text='采集目标（多个目标用英文逗号分隔）').grid(sticky='w', pady=(18, 5))
    goal = ttk.Entry(panel, width=54)
    goal.insert(0, 'starlight_pursuit=2')
    goal.grid(sticky='ew')
    mode = ttk.Combobox(panel, values=MODES, state='readonly')
    mode.current(0)
    mode.grid(sticky='ew', pady=12)
    trace = tk.BooleanVar()
    ttk.Checkbutton(panel, text='录制运动轨迹', variable=trace).grid(sticky='w')
    status = tk.StringVar(value='离线演练使用两个模拟点。只读领航由你操作角色。\n自动采集会发送键鼠输入，实机按 F12 或 End 急停。')
    ttk.Label(panel, textvariable=status, wraplength=440, justify='left').grid(sticky='w', pady=18)
    buttons = ttk.Frame(panel)
    buttons.grid(sticky='e')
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
                        start.configure(state='normal')
                        tabs.tab(1, state='normal')
                        guide.configure(state='normal')
                        cancel.configure(state='disabled')
                    return
                status.set(message)
        except Empty:
            root.after(100, poll)

    def launch():
        stop.clear()
        start.configure(state='disabled')
        tabs.tab(1, state='disabled')
        guide.configure(state='disabled')
        cancel.configure(state='normal')
        status.set('正在加载地图和采集点…')
        Thread(target=run_session, args=(goal.get(), mode.get(), trace.get(), stop, messages)).start()
        poll()

    def close():
        nonlocal closing
        if start.instate(['disabled']):
            closing = True
            stop.set()
            status.set('正在停止并释放按键…')
        else:
            root.destroy()

    guide_file = Path(__file__).resolve().parent / 'routes' / 'starlight_pursuit.html'
    guide = ttk.Button(buttons, text='星光的追寻 · 跟跑手册',
                       command=lambda: webbrowser.open(guide_file.as_uri()))
    guide.pack(side='left')
    cancel = ttk.Button(buttons, text='停止', command=stop.set, state='disabled')
    cancel.pack(side='left', padx=8)
    start = ttk.Button(buttons, text='开始', command=launch)
    start.pack(side='left')
    root.protocol('WM_DELETE_WINDOW', close)
    root.mainloop()


if __name__ == '__main__':
    main()
