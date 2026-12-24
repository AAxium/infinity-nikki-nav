"""心愿洞窟 P3 的载具、空中与落地画面复测。没有实机设备或按键接口。"""
from tasks.pursuit_cave_hud import FIRST
from tasks.pursuit_cave_motion import continuous, match_scene
from tasks.visual_flow import compile_steps, execute


# 原片取 3 的倍数帧作地标。其余两个相位分别确认，禁止拿模板本身作回执。
MARKS = {
    'bow': (3651, 'jump_ready', 14), 'pier': (3864, 'jump_ready', 14),
    'pond': (5784, 'jump_ready', 24), 'air': (5814, 'floating', 24),
    'bank': (5889, 'jump_ready', 27), 'cloud': (6471, 'jump_ready', 27),
    'web': (6669, 'jump_ready', 27), 'exit': (7113, 'small', 34),
}


def _locate(samples, flags, reference):
    """在整段录像中匹配，后续才检查次序。相同地标在远处重复出现则拒绝。"""
    if reference not in samples:
        raise ValueError('缺少地标模板')
    scene, tile = samples[reference]
    hits = {i for i, (view, pos) in samples.items()
            if i % 3 and 0 <= i-FIRST < len(flags) and flags[i-FIRST]
            and pos @ tile >= .91 and match_scene(view, scene, aligned=True)}
    receipts = []
    for phase in (1, 2):
        pairs = sorted(i for i in hits if i % 3 == phase and i-3 in hits)
        if not pairs or any(b-a != 3 for a, b in zip(pairs, pairs[1:])):
            raise ValueError('地标未连续确认或重复出现')
        receipts.append(pairs[0])
    if abs(receipts[0] - receipts[1]) > 3:
        raise ValueError('两路地标确认不同步')
    if any(abs(i-reference) > 15 for i in receipts):
        raise ValueError('地标偏离原片参考位置超过半秒')
    return hits, receipts


class _WaitReplay:
    """只向等待步骤提供一个相位的原片帧号，无 send 方法。"""
    def __init__(self, regions, start):
        self.regions = regions
        self.index = start-3

    def frame(self):
        self.index += 3
        return self.index

    def now(self):
        return self.index / 30

    def matches(self, frame, name):
        return frame in self.regions[name]

    def pause(self):
        pass

    def release(self):
        pass


def _ride(samples, states, points, hits, start, end):
    first = min(points[start])-3
    last = max(points[end])
    if not continuous(first/3, last/3) or any(i not in samples for i in range(first, last+1)):
        raise ValueError('搭乘期间轨迹中断或缺帧')
    section = slice(first-FIRST, last-FIRST+1)
    if not states['jump_ready'][section].all() or states['air_icon'][section].any():
        raise ValueError('搭乘期间离地或图标不稳定')
    step = dict(action='wait', before=[start], after=[end], timeout=10)
    for a, b in zip(points[start], points[end]):
        replay = _WaitReplay(hits, a-3)
        execute(compile_steps([step], replay, {}), replay, replay, log=lambda _: None)
        if replay.index != b:
            raise ValueError('等待结束时未命中对应地标')
    return dict(action='wait', start=start, end=end, first=max(points[start]), last=last)


def transit_report(samples, states, verified, special):
    counts = {r['count']: r['frame'] for r in verified}
    jumps = special['jump_simulation']['taps']
    frames, phases, rejected, waits = {}, {}, [], []
    for name, sequence in (('boat', ('bow', 'pier')), ('pool', ('pond', 'air', 'bank')),
                           ('lift', ('cloud', 'web')), ('cannon_exit', ('exit',))):
        hits, points = {}, {}
        try:
            for key in sequence:
                reference, state, count = MARKS[key]
                hits[key], points[key] = _locate(samples, states[state], reference)
                seen = [next((n for n, frame in reversed(counts.items()) if frame <= i), None)
                        for i in (min(points[key])-3, max(points[key]))]
                if seen != [count, count]:
                    raise ValueError(f'{key} 计数未稳定在 {count}')
            if any(max(points[a]) >= min(points[b])-3 for a, b in zip(sequence, sequence[1:])):
                raise ValueError('地标顺序不符')
            at = {key: max(pair) for key, pair in points.items()}
            if name in ('boat', 'lift'):
                if name == 'boat' and not any(at['pier'] < j['press_frame'] < j['receipt_frame'] < counts[17]
                                              for j in jumps):
                    raise ValueError('没有靠岸后的起跳回执')
                waits.append(_ride(samples, states, points, hits, *sequence))
            elif name == 'pool':
                if not continuous((min(points['pond'])-3)/3, at['bank']/3) or not any(
                        at['pond'] < j['press_frame'] < j['receipt_frame'] <= at['air'] < counts[27] < at['bank']
                        for j in jumps):
                    raise ValueError('未按顺序确认起跳、漂浮、27 颗和落地')
            else:
                # 发射时小地图消失。恢复后只认新轨迹上的地标，不跨段推算移动。
                chain = special['cannon']
                a = min(points['exit'])-3
                if ([e['action'] for e in chain] != ['investigate', 'fire']
                        or not counts[30] < chain[0]['confirmed'] < chain[1]['before']
                        or chain[1]['confirmed'] != counts[34] or counts[34] >= a
                        or continuous(chain[0]['before']/3, a/3) or not continuous(a/3, at['exit']/3)):
                    raise ValueError('炮台调查、发射或恢复轨迹证据不足')
        except (ValueError, TimeoutError) as exc:
            rejected.append(dict(section=name, reason=str(exc)))
        else:
            frames.update(at)
            phases.update(points)
    return dict(frames=frames, phases=phases, waits=waits, rejected=rejected)
