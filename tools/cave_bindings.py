"""把录像中的能力状态转换为离线按键假设。无法从手柄图标读出用户的键鼠设置。"""
from core.vision.heading import angular_diff_deg
from tasks.pursuit_cave_hud import FIRST
from tasks.pursuit_navigation import number
from tasks.visual_flow import KEYS, compile_steps, execute, turn_delta


STATES = {
    'shrink': ('normal', 'small'),
    'restore': ('small', 'normal'),
    'glide': ('airborne', 'floating'),
    'investigate': ('prompt', 'fire'),
    'fire': ('fire', 'arrived'),
}


def validate_bindings(spec):
    if not isinstance(spec, dict) or spec.get('simulation') is not True or not isinstance(spec.get('keys'), dict):
        raise ValueError('仅接受带 simulation: true 的离线键位文件')
    if set(spec) - {'simulation', 'keys', 'pixels_per_degree'}:
        raise ValueError('未知的模拟参数')
    for action, key in spec['keys'].items():
        if action not in STATES or not isinstance(key, str) or key not in KEYS:
            raise ValueError('未知特殊动作或模拟按键')
    if 'pixels_per_degree' in spec:
        number(spec['pixels_per_degree'], .1, 100, '每度鼠标偏移')
    return spec


class _StateMarkers:
    def __init__(self, states, arrived):
        self.regions = {*states, 'arrived'}
        self.states = states
        self.arrived = arrived

    def matches(self, frame, name):
        if name == 'arrived':
            # 两路回放分别确认过的 34 颗读数。只在实际命中的帧上算证据。
            return frame in self.arrived
        return bool(self.states[name][frame-FIRST])


class _StateReplay:
    def __init__(self, event):
        self.index = event['before']-4
        self.limit = event['confirmed']
        self.pressed = None

    def frame(self):
        self.index += 1
        if self.index > self.limit:
            raise ValueError('特殊动作的后置画面未确认')
        return self.index

    def now(self):
        return self.index / 30

    def send(self, step):
        self.pressed = self.index

    def release(self):
        pass

    def pause(self):
        pass


def simulate_event(markers, event, key):
    kind = event['action']
    old, new = STATES[kind]
    raw = dict(before=[old], after=[new], timeout=3)
    bindings = {}
    if kind in ('shrink', 'restore'):
        raw.update(action='ability', ability='变小', form=[old, new])
        bindings['变小'] = key
    elif kind == 'glide':
        raw.update(action='glide', ability='漂浮')
        bindings['漂浮'] = key
    else:
        raw.update(action='key', key=key)
    device = _StateReplay(event)
    steps = compile_steps([raw], markers, bindings)
    execute(steps, markers, device, log=lambda _: None)
    if device.pressed is None or device.index < event['after']:
        raise ValueError('特殊动作已经完成或过早命中')
    return dict(action=kind, key=key, press_frame=device.pressed, receipt_frame=device.index)


def simulate_bindings(spec, special, states, turns, arrived):
    validate_bindings(spec)
    markers = _StateMarkers(states, arrived)
    taps, skipped = [], []
    for event in sorted(special['changes'] + special['cannon'], key=lambda e: e['before']):
        key = spec['keys'].get(event['action'])
        if not key:
            skipped.append(dict(**event, reason='没有对应键位'))
            continue
        try:
            taps.append(simulate_event(markers, event, key))
        except (ValueError, TimeoutError) as exc:
            skipped.append(dict(**event, reason=str(exc)))
    pulses = []
    if 'pixels_per_degree' in spec:
        for turn in turns:
            # 图像坐标顺时针为正。只给首次水平脉冲，后续量取决于实机视角反馈。
            degrees = angular_diff_deg(turn['degrees'], 0)
            dx = max(-72, min(72, round(degrees * spec['pixels_per_degree'])))
            pulses.append(dict(**turn, initial_dx=turn_delta({'dx': dx})))
    return dict(simulation=True, profile=spec, taps=taps, skipped=skipped, turn_probes=pulses)
