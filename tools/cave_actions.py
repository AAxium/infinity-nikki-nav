"""用 P3 中未参与动作推断的帧复测起止地标。每个片段独立，禁止串成实机宏。"""
from tasks.pursuit_cave import GROUPS, COUNTS
from tasks.pursuit_cave_motion import SPECIAL, match_scene
from tasks.visual_flow import compile_steps, execute
from tools.cave_bindings import simulate_bindings, simulate_jumps
from tools.cave_transit import transit_report


class _Gates:
    def __init__(self, before, after, aligned):
        self.regions = {'start': before, 'end': after}
        self.aligned = aligned

    def matches(self, sample, name):
        scene, minimap = self.regions[name]
        return sample[1] @ minimap >= .91 and match_scene(sample[0], scene, aligned=self.aligned and name == 'end')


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
        if self.index is None:
            raise ValueError('起点未连续确认' if self.down is None else '终点未连续确认')
        if self.index not in self.samples:
            raise ValueError(f'缺少第 {self.index} 帧')
        return self.samples[self.index]

    def send(self, step):
        self.down = self.index

    def pause(self):
        pass

    def release(self):
        if self.down is not None and self.up is None:
            self.up = self.index


def clip_gates(samples, first, last, action):
    if first not in samples or last not in samples:
        raise ValueError('缺少起止参考画面')
    # 仅看推断用的 10 Hz 参考帧。若终点地形在更早处已出现，要求精确对齐。
    scene, minimap = samples[last]
    aligned = action == 'climb' or any(
        samples[i][1] @ minimap >= .90 and match_scene(samples[i][0], scene)
        for i in range(first, last-3, 3) if i in samples)
    return _Gates(samples[first], samples[last], aligned)


def simulate(samples, start, end, action, key):
    first, last = start*3, end*3
    gates = clip_gates(samples, first, last, action)
    device = _Clip(samples, first, last)
    raw = dict(action='move' if action in ('climb', 'passage') else action, direction=key,
               before=['start'], after=['end'], timeout=2.)
    steps = compile_steps([raw], gates, {})
    execute(steps, gates, device, log=lambda _: None)
    if device.down != first+1:
        raise ValueError(f'起点未按时命中，按下帧 {device.down}，预期 {first+1}')
    if not last-3 <= device.up <= last+1:
        timing = '提前' if device.up < last-3 else '延后'
        raise ValueError(f'终点{timing}命中，松开帧 {device.up}，预期 {last-3} 至 {last+1}')
    return dict(press_frame=device.down, release_frame=device.up,
                hold_ms=round((device.up-device.down)*1000/30),
                direction=key, tap=steps[0].get('key'))


def verify_clips(samples, moves, verified):
    """合并步行段未通过时，仅按原有的 6 个采样间隔拆回复测，不移动边界。"""
    clips, rejected = [], []

    def check(start, end, action, key):
        group = next(g for g, reading in zip(GROUPS, verified[1:]) if reading['frame'] > start*3)
        row = dict(start=start/10, end=end/10, action=action, target=group['last'], scene=group['scene'])
        try:
            command = simulate(samples, start, end, action, key)
        except (TimeoutError, ValueError) as exc:
            row['reason'] = str(exc)
        else:
            row.update(command)
        return row

    for start, end, action, key in sorted(moves):
        row = check(start, end, action, key)
        if 'reason' not in row:
            clips.append(row)
            continue
        rejected.append(row)
        # 只复查由相邻同方向步行窗口合成、且全段帧齐全的候选。
        if (action == 'move' and end-start in (12, 18)
                and all(i in samples for i in range(start*3-1, end*3+2))):
            row['parts'] = [check(i, i+6, action, key) for i in range(start, end, 6)]
            for part in row['parts']:
                if 'reason' not in part:
                    clips.append(dict(**part, split_from=row['start']))
    return clips, rejected


def action_report(motion, readings, normalized, bindings=None):
    if [r['count'] for r in readings] != list(COUNTS) or [r['count'] for r in normalized] != list(COUNTS):
        raise ValueError('两组读数必须按顺序核对到 40/40')
    verified = [dict(count=a['count'], frame=max(a['frame'], b['frame']))
                for a, b in zip(readings, normalized)]
    moves, turns, pending = motion.infer(verified)
    special = motion.hud.report(verified)
    moves.extend(motion.passages(verified, special['changes']))
    for climb in special['climbs']:
        # 与平地相同，每段最长 1.8 秒。长攀爬在中间地标重新验收。
        a, b = climb['start']//3, climb['end']//3
        parts = (b-a+17)//18
        for i in range(parts):
            moves.append((a+(b-a)*i//parts, a+(b-a)*(i+1)//parts, 'climb', 'W'))
    clips, rejected = verify_clips(motion.samples, moves, verified)
    passage_forms = {}
    for clip in clips:
        if clip['action'] == 'passage':
            frame = clip['press_frame']
            receipt = next(e for e in reversed(special['changes'])
                           if e['confirmed'] < frame and e['action'] in ('shrink', 'restore'))
            clip['form_confirmed'] = receipt['confirmed']
            clip['form'] = 'small' if receipt['action'] == 'shrink' else 'normal'
            passage_forms[str(frame)] = clip['form']
    gaps = []
    cursor = verified[0]['frame']
    for clip in clips:
        if clip['press_frame'] > cursor:
            gaps.append([cursor, clip['press_frame']])
        cursor = clip['release_frame']
    if cursor < verified[-1]['frame']:
        gaps.append([cursor, verified[-1]['frame']])
    timeline = [[c['press_frame'], c['release_frame'], c['direction'], c['tap']] for c in clips]
    jumps = simulate_jumps(special['jumps'], motion.hud.states, clips)
    special['jump_simulation'] = jumps
    transit = transit_report(motion.samples, motion.hud.states, verified, special)
    jump_windows = [[t['press_frame'], t['receipt_frame']] for t in jumps['taps']]
    if bindings is not None:
        arrived = {r['frame'] for rows in (readings, normalized) for r in rows if r['count'] == 34}
        special['key_simulation'] = simulate_bindings(bindings, special, motion.hud.states, turns, arrived)
    return dict(draft=True, simulation=True, clips=clips, simulated_keys=timeline, rejected=rejected,
                confirmed_frames={str(r['count']): r['frame'] for r in verified}, transit=transit,
                hud=special, jump_windows=jump_windows, passage_forms=passage_forms,
                turns_unscaled=turns, pending_takeoffs=pending, uncovered_frames=gaps,
                special=[dict(start=a/10, end=b/10, scene=name) for a, b, name in SPECIAL],
                note='各段独立，仅代表同源画面复测。按键时长为模拟值。键位和转向参数由离线配置提供，未经实机验证。')
