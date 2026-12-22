"""用 P3 中未参与动作推断的帧复测起止地标。每个片段独立，禁止串成实机宏。"""
from tasks.pursuit_cave import GROUPS, COUNTS
from tasks.pursuit_cave_motion import SPECIAL, match_scene
from tasks.visual_flow import compile_steps, execute


class _Gates:
    def __init__(self, before, after):
        self.regions = {'start': before, 'end': after}

    def matches(self, sample, name):
        scene, minimap = self.regions[name]
        return sample[1] @ minimap >= .91 and match_scene(sample[0], scene)


class _Clip:
    """仅推进原片时钟，模拟按键到松键，不接收或持有任何实机设备。"""

    def __init__(self, samples, first, last):
        self.frames = iter(i for i in range(first-1, last+2) if i % 3)
        self.samples = samples
        self.index = first-2
        self.down = self.up = None

    def now(self):
        return self.index/30

    def frame(self):
        self.index = next(self.frames, None)
        if self.index not in self.samples:
            raise ValueError('缺帧或终点未连续确认')
        return self.samples[self.index]

    def send(self, step):
        self.down = self.index

    def pause(self):
        pass

    def release(self):
        if self.down is not None and self.up is None:
            self.up = self.index


def simulate(samples, start, end, action, key):
    first, last = start*3, end*3
    if first not in samples or last not in samples:
        raise ValueError('缺少起止参考画面')
    gates = _Gates(samples[first], samples[last])
    device = _Clip(samples, first, last)
    raw = dict(action=action, direction=key, before=['start'], after=['end'], timeout=2.0)
    steps = compile_steps([raw], gates, {})
    execute(steps, gates, device, log=lambda _: None)
    if device.down != first+1 or not last-3 <= device.up <= last+1:
        raise ValueError('起止地标提前或延后命中')
    return dict(press_frame=device.down, release_frame=device.up,
                hold_ms=round((device.up-device.down)*1000/30),
                direction=key, tap=steps[0].get('key'))


def action_report(motion, readings, normalized):
    if [r['count'] for r in readings] != list(COUNTS) or [r['count'] for r in normalized] != list(COUNTS):
        raise ValueError('两组读数必须按顺序核对到 40/40')
    verified = [dict(count=a['count'], frame=max(a['frame'], b['frame']))
                for a, b in zip(readings, normalized)]
    moves, turns, pending = motion.infer(verified)
    clips, rejected = [], []
    for start, end, action, key in moves:
        group = next(g for g, reading in zip(GROUPS, verified[1:]) if reading['frame'] > start*3)
        row = dict(start=start/10, end=end/10, action=action, target=group['last'], scene=group['scene'])
        try:
            command = simulate(motion.samples, start, end, action, key)
        except (TimeoutError, ValueError) as exc:
            rejected.append(dict(**row, reason=str(exc)))
        else:
            clips.append(dict(**row, **command))
    gaps = []
    cursor = verified[0]['frame']
    for clip in clips:
        if clip['press_frame'] > cursor:
            gaps.append([cursor, clip['press_frame']])
        cursor = clip['release_frame']
    if cursor < verified[-1]['frame']:
        gaps.append([cursor, verified[-1]['frame']])
    timeline = [[c['press_frame'], c['release_frame'], c['direction'], c['tap']] for c in clips]
    return dict(draft=True, simulation=True, clips=clips, simulated_keys=timeline, rejected=rejected,
                turns_unscaled=turns, pending_takeoffs=pending, uncovered_frames=gaps,
                special=[dict(start=a/10, end=b/10, scene=name) for a, b, name in SPECIAL],
                note='各段独立，仅代表同源画面复测。按键时长为模拟值。转向角未换算鼠标量，漂浮和变小未绑定。')
