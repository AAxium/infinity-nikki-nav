"""P3 方向片段的离线时间复测。只评估地标，不生成或延长按键。"""
import numpy as np

from tasks.pursuit_cave_motion import match_scene
from tools.cave_actions import clip_gates


def _scan(first, last, start_hits, end_hits, stride, phase):
    """从参考起点前 0.4 秒开始。保留原片时钟，不等待参考位置才开始找起点。"""
    start = stop = previous = None
    left = first-12
    for frame in range(left + (phase-left) % stride, last+13, stride):
        at_start, at_end = frame in start_hits, frame in end_hits
        if start is None:
            if at_start and at_end:
                return 'X'
            if at_start and previous:
                start = frame
                previous = None
            else:
                previous = at_start
        else:
            if at_end and previous:
                stop = frame
                break
            previous = at_end
    if start is None:
        return 'B'
    if abs(start-first) > 3:
        return 'E' if start < first else 'L'
    if stop is None:
        return 'N'
    if abs(stop-last) > 3:
        return 'P' if stop < last else 'D'
    return 'V'


def _outside(hits, first, last):
    # 片段外单帧相似不足以误触发。记录同一 10 Hz 相位两次都相似的第二帧。
    other = {i for i in hits if i < first-12 or i > last+12}
    return sorted(i for i in other if i-3 in other)


def _guard_start(samples, gates, first):
    """只用推断相位。若起点提前连续出现，验收时还须检查地形位置。"""
    previous = False
    for i in range(first-12, first-3, 3):
        if i not in samples:
            raise ValueError(f'缺少起点前第 {i} 帧')
        match = gates.matches(samples[i], 'start')
        if previous and match:
            return True
        previous = match
    return False


def timing_checks(report):
    """将起点选择和片段外的重复命中压缩为可嵌入手册的记录。"""
    result = {}
    for key, row in report.items():
        guarded = row['guard_start']
        check = row['aligned'] if guarded else row['strides']['3']
        if row['outside_aligned' if guarded else 'outside_start']:
            check += 'S'
        if row['outside_end']:
            check += 'T'
        result[key] = check
    return result


def timing_report(samples, clips):
    """保留普通起点和严格对齐的独立结果。用参考相位决定该片段的判据。"""
    if not clips:
        return {}
    indices = np.array([i for i in samples if i % 3], dtype=int)
    if not indices.size:
        raise ValueError('没有独立的起止复测帧')
    tiles = np.stack([samples[i][1] for i in indices])
    results = {}
    for clip in clips:
        first, last = round(clip['start']*30), round(clip['end']*30)
        gates = clip_gates(samples, first, last, clip['action'])
        if any(i not in samples for i in range(first-12, last+13)):
            raise ValueError(f'第 {first} 帧起的复测区间不完整')
        guarded = _guard_start(samples, gates, first)

        def hits(name):
            # 预筛小地图，最后按实际门限逐帧核对，保留浮点计算余量。
            near = indices[(tiles @ gates.regions[name][1]) >= .9099]
            return {int(i) for i in near if gates.matches(samples[i], name)}

        start, end = hits('start'), hits('end')
        aligned = {i for i in start if match_scene(samples[i][0], samples[first][0], aligned=True)}

        def phases(group, stride):
            # 步长为 3 的倍数，跳过动作推断使用的所有帧。
            return ''.join(_scan(first, last, group, end, stride, phase)
                           for phase in range(stride) if phase % 3)

        results[str(clip['press_frame'])] = dict(
            strides={str(step): phases(start, step) for step in (3, 6, 9, 12)},
            guard_start=guarded, aligned=phases(aligned, 3),
            outside_start=_outside(start, first, last),
            outside_aligned=_outside(aligned, first, last),
            outside_end=_outside(end, first, last),
        )
    return results
