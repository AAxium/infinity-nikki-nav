import os
import sys
import time
import json
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def prepare():
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    (ROOT / 'logs').mkdir(parents=True, exist_ok=True)
    options_path = ROOT / 'configs' / 'Basic Options.json'
    options_path.parent.mkdir(parents=True, exist_ok=True)
    options = json.loads(options_path.read_text(encoding='utf-8')) if options_path.exists() else {}
    options.update({'Create Desktop Shortcut': False, 'Create Start Menu Shortcut': False,
                    'Auto Resize Game Window': False, 'Enable MCP Server': False})
    options_path.write_text(json.dumps(options, ensure_ascii=False, indent=2), encoding='utf-8')
    if sys.stdout is None:
        sys.stdout = open(ROOT / 'logs' / 'startup.log', 'a', encoding='utf-8', buffering=1)
    if sys.stderr is None:
        sys.stderr = sys.stdout


def main(mode):
    prepare()
    from ok import OK
    from config import config
    settings = deepcopy(config)
    settings['gui'] = {'type': 'qt'} if mode == 'gui' else None
    settings['mcp']['enabled'] = mode == 'mcp'
    runtime = OK(settings)
    try:
        if mode == 'mcp':
            runtime.start_mcp_server()
        controller = (runtime.headless_app if mode == 'mcp' else runtime.app).start_controller
        original_check = controller.check_device_error
        def check_with_foreground():
            prepare_target(runtime, settings)
            return original_check()
        controller.check_device_error = check_with_foreground
        runtime.start()
    finally:
        runtime.quit()
        if runtime._mcp_server is not None:
            runtime._mcp_server.join()
    return 0


def prepare_target(runtime, settings):
    """Refresh the verified game window before foreground capture preparation."""
    import win32gui
    import win32process
    import psutil
    candidates = []
    def select(hwnd, unused):
        if (win32gui.GetClassName(hwnd) == 'UnrealWindow'
                and settings['windows']['title'].search(win32gui.GetWindowText(hwnd))):
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if psutil.Process(pid).name() == 'X6Game-Win64-Shipping.exe':
                candidates.append(hwnd)
    win32gui.EnumWindows(select, None)
    if len(candidates) != 1:
        raise RuntimeError('请先启动并登录一个无限暖暖客户端')
    manager = runtime.device_manager
    manager.hwnd_window.hwnd = candidates[0]
    manager.hwnd_window.top_hwnd = candidates[0]
    wait_for_foreground(manager.hwnd_window)
    manager.do_refresh(True)
    manager.do_start()


def wait_for_foreground(window, timeout=8.0):
    """只尝试切换一次，给 Windows 或用户留出恢复前台的时间。"""
    if window.is_foreground():
        return
    window.bring_to_front()
    if window.is_foreground():
        return
    print(f'请在 {timeout:g} 秒内单击无限暖暖窗口，保持游戏画面无遮挡。', flush=True)
    deadline = time.monotonic() + timeout
    while not window.is_foreground():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError('等待游戏回到前台超时，已取消本次操作。请切回游戏后重试。')
        time.sleep(min(0.2, remaining))
