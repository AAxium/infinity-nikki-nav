"""画面驱动的追寻与心愿流程。默认不连接游戏，实机输入必须显式选择。"""

import argparse
import json
import sys
import time
from pathlib import Path

import cv2

from core.cli_encoding import configure_utf8_streams
from core.contracts import ControlCommand
from core.input_ctrl import (
    GameWindowLocator,
    SafeInputExecutor,
    Win32BitBltCapture,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowNotFoundError,
    enable_dpi_awareness,
)
from core.reference_frame import FULL_HD, check_client, load_source
from core.safety import SafetyGuard
from core.input_ctrl.permissions import require_input_access
from tasks.daily_plan import describe_plan, plan_daily
from tasks.pursuit import pursue, read_timing
from tasks.visual_flow import (
    DIRECTIONS,
    compile_steps,
    daily_steps,
    execute,
    image,
    load_profile,
    read_daily,
    turn_delta,
)


class Replay:
    daily = False

    def __init__(self, directory):
        self.frames = iter(sorted(directory.glob('*.png')))
        self.directory = directory
        self.timestamps = None
        self.tick = 0
        self.sent = []

    def load_timing(self):
        path = self.directory / 'timestamps.json'
        if not path.exists():
            return
        stamps = read_timing(self.directory, len(list(self.directory.glob('*.png'))))
        self.timestamps = [t-stamps[0] for t in stamps]

    def frame(self):
        path = next(self.frames, None)
        if path is None:
            raise ValueError('回放帧不足，不能确认完成')
        self.tick += 1
        return load_source(path) if self.daily else image(path)

    def now(self):
        if self.timestamps is not None:
            return self.timestamps[self.tick-1] if self.tick else 0
        return self.tick / 20

    def send(self, step):
        self.sent.append(step)

    def pause(self):
        pass

    def release(self):
        pass


class Live:
    daily = False
    now = staticmethod(time.monotonic)

    def __init__(self, capture, guard, stop=None):
        self.stop = stop
        self.capture = capture
        self.guard = guard
        self.executor = SafeInputExecutor(
            guard, Win32KeyboardDriver(register_atexit=True), Win32MouseDriver()
        )
        self.window = capture.locator.locate()
        self.last_frame = 0

    def _check_estop(self):
        if self.stop is not None and self.stop.is_set():
            self.guard.trigger_estop('USER_STOP')
        if self.guard.is_stopped or self.guard.poll_once() is True:
            self.executor.keyboard.release_all()
            raise RuntimeError(f'窗口变化、失焦或急停：estop:{self.guard.stop_reason or "stopped"}')

    def check(self):
        self._check_estop()
        try:
            current = self.capture.locator.locate()
        except WindowNotFoundError:
            self.executor.keyboard.release_all()
            raise
        same = (current.hwnd, current.pid, current.client_rect) == (
            self.window.hwnd,
            self.window.pid,
            self.window.client_rect,
        )
        ok, reason = self.executor.enforce_guard(same and current.is_foreground)
        if not ok:
            raise RuntimeError(f'窗口变化、失焦或急停：{reason}')
        return current

    def frame(self):
        current = self.check()
        packet = self.capture.capture(window_info=current)
        self._check_estop()
        if packet.client_rect != self.window.client_rect or not packet.is_foreground:
            raise RuntimeError('截屏窗口不一致')
        check_client(packet.raw_size, payment=self.daily)
        self.last_frame = packet.timestamp_monotonic
        return packet.raw_bgr if self.daily else packet.norm_bgr

    def send(self, step):
        self.check()
        try:
            require_input_access(self.window.pid)
        except (OSError, RuntimeError):
            self.release()
            raise
        if self.now() - self.last_frame > 0.2:
            raise RuntimeError('画面已过期')
        keyboard = self.executor.keyboard
        failures = keyboard.failed_dispatch_count
        action = step['action']
        if action == 'hold':
            self.executor.keyboard.key_down(step['key'])
        elif action == 'turn':
            if self.executor.mouse.move_relative(turn_delta(step), 0) != 1:
                raise RuntimeError('水平转向输入失败')
        elif action == 'click':
            import win32api

            mouse = self.executor.mouse
            x, y = mouse.norm_to_screen(*step['point'], self.window.client_rect)
            mouse.move_absolute_screen(x, y)
            self.check()
            try:
                px, py = win32api.GetCursorPos()
            except win32api.error as exc:
                raise RuntimeError('无法确认鼠标位置，已取消点击') from exc
            if max(abs(px - x), abs(py - y)) > 3:
                raise RuntimeError('鼠标未到达目标，已取消点击')
            if self.now() - self.last_frame > 0.2:
                raise RuntimeError('点击前画面已过期')
            try:
                if mouse.mouse_down() != 1:
                    raise RuntimeError('鼠标按下失败')
                self.guard.estop_event.wait(0.03)
            finally:
                if mouse.mouse_up() != 1:
                    raise RuntimeError('鼠标松开失败，请检查鼠标状态')
        else:
            cmd = ControlCommand(
                move_vec=DIRECTIONS[step.get('direction', '')],
                jump=action == 'jump',
                interact_key=step['key'] if action in ('ability', 'glide', 'key') else None,
            )
            ok, reason = self.executor.execute_command(cmd, is_foreground=True)
            if not ok:
                raise RuntimeError(reason)
        if keyboard.failed_dispatch_count != failures:
            self.release()
            raise RuntimeError(keyboard.last_dispatch_error or '键盘输入失败')

    def pause(self):
        self.guard.estop_event.wait(0.035)
        self.check()

    def release(self):
        keyboard = self.executor.keyboard
        failures = keyboard.failed_dispatch_count
        keyboard.release_all()
        if keyboard.failed_dispatch_count != failures:
            raise RuntimeError(keyboard.last_dispatch_error or '键盘松键失败，请检查按键状态')


def run(config, markers, device, log=print, *, prepare_only=False):
    if sum(k in config for k in ('daily', 'route', 'pursuit')) != 1:
        raise ValueError('请只指定日常或路线一种流程')
    if isinstance(device, (Live, Replay)):
        device.daily = 'daily' in config
    if 'pursuit' in config:
        if isinstance(device, Replay) and 'sections' in config['pursuit']:
            device.load_timing()
        pursue(config, markers, device, log, prepare_only=prepare_only, require_run=not prepare_only)
        if prepare_only:
            log('已完成预选检查，未执行路线')
            return 'prepared'
        return 'completed'
    if prepare_only:
        raise ValueError('仅追寻配置支持预选')
    if 'daily' in config:
        first = device.frame()
        if isinstance(device, Live):
            for field in ('score', 'energy', 'stock_units'):
                for name in config['daily'].get(field, {}):
                    if name not in markers.native:
                        raise ValueError(f'实机心愿需要 1080p 原图标定：{name}')
        data = read_daily(config['daily'], markers, first)
        device.pause()
        if data != read_daily(config['daily'], markers, device.frame()):
            raise ValueError('两帧心愿数据不一致')
        log(describe_plan(plan_daily(data)))
        raw = daily_steps(data, config['recipes'], markers)
        if isinstance(device, Live):
            for step in raw:
                for name in step['before'] + step['after']:
                    if name.startswith(('count/', 'cost/', 'balance/')) and name not in markers.native:
                        raise ValueError(f'实机消费需要 1080p 原图标定：{name}')
        if (
            isinstance(device, Live)
            and raw
            and not {'refill', 'stock/low'}.issubset(config['recipes'].get('blocked', []))
        ):
            raise ValueError('实机心愿须标定补充体力与材料不足画面')
    else:
        raw = config['route']
        if not isinstance(raw, list) or not raw:
            raise ValueError('空路线')
    steps = compile_steps(raw, markers, config.get('bindings', {}))
    execute(steps, markers, device, log)
    log(f'已核对 {len(steps)} 步画面结果')
    return 'completed'


def save_capture(path, packet, *, full_hd=False):
    frame = packet.raw_bgr if full_hd else packet.norm_bgr
    height, width = frame.shape[:2]
    if full_hd and (width, height) != FULL_HD:
        raise ValueError(f'游戏客户区为 {width}×{height}，请调至 1920×1080 后重试')
    png = cv2.imencode('.png', frame)[1]
    with path.open('xb') as out:
        out.write(png.tobytes())


def record(directory, capture, guard, seconds):
    """只读采集，不创建输入驱动。每次写入新目录，不与旧回放混合。"""
    directory.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    count = 0
    timestamps = []
    while not guard.is_stopped and time.monotonic() - start < seconds:
        tick = time.monotonic()
        frame = capture.capture().norm_bgr
        with (directory / f'{count:05d}.png').open('xb') as out:
            out.write(cv2.imencode('.png', frame)[1].tobytes())
        timestamps.append(tick - start)
        count += 1
        guard.estop_event.wait(max(0, 0.05 - (time.monotonic() - tick)))
    (directory / 'timestamps.json').write_text(json.dumps(timestamps), encoding='utf8')
    return count


def main(argv=None):
    configure_utf8_streams()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', type=Path, nargs='?', help='本地校准 JSON')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--record', type=Path, help='只读录制到新目录，目标 20 帧/秒')
    parser.add_argument('--seconds', type=int, default=10, help='录制秒数，1 到 30')
    mode.add_argument('--capture', type=Path, help='仅保存一张前台游戏截图')
    mode.add_argument('--check-input', action='store_true', help='只读检查游戏窗口及输入权限，不发送输入')
    parser.add_argument('--1080p', dest='full_hd', action='store_true', help='仅配合 --capture 保存 1920×1080 客户区原图')
    mode.add_argument('--scan', type=Path, help='从截图识别六项心愿或追寻分段，输出 JSON')
    parser.add_argument('--report', type=Path, help='回放结果与模拟输入 JSON，写入新文件')
    mode.add_argument('--replay', type=Path, help='仅回放按文件名排序的 PNG')
    mode.add_argument('--live', action='store_true', help='执行已校准的追寻路线，会输入键鼠')
    mode.add_argument('--live-daily', action='store_true', help='执行心愿，可能扫荡一次和兑换闪亮泡泡')
    parser.add_argument('--prepare-only', action='store_true', help='仅追寻预选，可配合 --live 或 --replay')
    args = parser.parse_args(argv)
    if args.full_hd and not args.capture:
        parser.error('--1080p 仅用于 --capture')
    if args.prepare_only and not (args.live or args.replay):
        parser.error('--prepare-only 需要 --live 或 --replay')
    try:
        if args.report and not args.replay:
            parser.error('--report 仅用于离线回放')
        if args.check_input:
            if sys.platform != 'win32':
                raise RuntimeError('输入权限检查仅支持 Windows')
            import win32api

            try:
                enable_dpi_awareness()
                window = GameWindowLocator().locate()
            except win32api.error as exc:
                raise RuntimeError(f'无法枚举游戏窗口，请在桌面会话重试：{exc}') from exc
            print(require_input_access(window.pid))
            if not window.is_foreground:
                raise RuntimeError('游戏不在前台')
            print('前台和权限检查通过，未发送输入')
            return 0
        if args.record and not 1 <= args.seconds <= 30:
            parser.error('录制时间应为 1 到 30 秒')
        if not args.capture and not args.record:
            if not args.profile:
                parser.error('缺少配置文件')
            config, markers = load_profile(args.profile)
            if args.scan:
                if 'sections' in config.get('pursuit', {}):
                    from tasks.pursuit_sections import SectionReader
                    data = SectionReader(config['pursuit'], markers, scan_only=True).scan(image(args.scan))
                else:
                    data = read_daily(config['daily'], markers, load_source(args.scan))
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0
            if args.replay:
                print('离线回放，不发送输入')
                device = Replay(args.replay)
                if args.report:
                    with args.report.open('x', encoding='utf8') as report:
                        events = []

                        def trace(message):
                            print(message)
                            events.append({'frame': device.tick, 'message': message})

                        result = {
                            'passed': False,
                            'stage': 'failed',
                            'events': events,
                            'inputs': device.sent,
                        }
                        try:
                            result['stage'] = run(
                                config, markers, device, trace, prepare_only=args.prepare_only
                            )
                            result['passed'] = True
                        except Exception as exc:
                            result['error'] = str(exc)
                            raise
                        finally:
                            result['frames'] = device.tick
                            json.dump(result, report, ensure_ascii=False, indent=2)
                else:
                    run(config, markers, device, prepare_only=args.prepare_only)
                return 0
            if config.get('draft') or config.get('simulation') or args.live_daily != ('daily' in config):
                raise ValueError('模拟配置或实机模式与配置不符')
        if sys.platform != 'win32':
            raise RuntimeError('前台截图和实机操作仅支持 Windows')
        enable_dpi_awareness()
        print('请在 5 秒内切到游戏并保持前台，F12 或 End 停止。', flush=True)
        with (
            SafetyGuard() as guard,
            Win32BitBltCapture(GameWindowLocator(), require_foreground=True) as capture,
        ):
            if guard.estop_event.wait(5):
                raise RuntimeError('已急停')
            if args.record:
                count = record(args.record, capture, guard, args.seconds)
                print(f'已保存 {count} 帧')
            elif args.capture:
                save_capture(args.capture, capture.capture(), full_hd=args.full_hd)
            else:
                run(config, markers, Live(capture, guard), prepare_only=args.prepare_only)
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, cv2.error, AttributeError) as exc:
        print(f'流程停止：{exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
