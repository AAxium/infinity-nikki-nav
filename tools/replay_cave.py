"""用合集 P3 验证心愿洞窟全部组末计数，验证通过后才导出只读跟跑模板。"""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tasks.pursuit_cave import AREA, COUNTS, REPLAY, TEMPLATES, CaveProgress, anchors, panel_patch
from tasks.pursuit_replay import counter_patch
from tools.record_pursuit import write_json


def check_source(cap, video):
    fps = REPLAY['fps']
    if (not cap.isOpened() or video.name.lower() != 'bv1mbdybaelq_p3.mp4'
            or cap.get(cv2.CAP_PROP_FRAME_COUNT) != 7746
            or not abs(cap.get(cv2.CAP_PROP_FPS) - fps) <= .01
            or (cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) != (852, 480)):
        raise ValueError('需要心愿洞窟 P3 原片 BV1mBDYBAELq_p3.mp4，852×480，30 fps，共 7746 帧')
    return fps


def _verify(counters, panels, samples, fps, label):
    guide = CaveProgress(counters, panels)
    readings = []
    for i, (counter, panel) in samples.items():
        hint = guide.observe(counter, panel, i / fps)
        if hint:
            readings.append(dict(count=guide.milestones.confirmed, frame=i, second=round(i / fps, 3), hint=hint))
    if [row['count'] for row in readings] != list(COUNTS):
        raise ValueError(f'{label} 未按顺序确认 {guide.milestones.expected}/40，未导出模板')
    return readings


def sampling_report(counters, panels, samples, fps, *, strides=(3, 4, 5, 6, 9, 12)):
    """每个相位独立从零核对。按实际帧号筛选，排除模板帧时不平移采样时钟。"""
    result = []
    excluded = set(anchors())
    for step in strides:
        guides = [CaveProgress(counters, panels) for _ in range(step)]
        confirmations = [[] for _ in guides]
        for i, (counter, panel) in samples.items():
            if i in excluded:
                continue
            phase = i % step
            guide = guides[phase]
            if guide.observe(counter, panel, i / fps):
                confirmations[phase].append(i)
        for phase, guide in enumerate(guides):
            result.append(dict(step=step, phase=phase, frames=confirmations[phase],
                               confirmed=guide.milestones.confirmed, missing=guide.milestones.expected))
    return result


def run(video, output=None, *, actions=False, bindings=None, sampling=False):
    if bindings is not None:
        from tools.cave_bindings import validate_bindings
        validate_bindings(bindings)
        actions = True
    if actions:
        from tasks.pursuit_cave_motion import CaveMotion
        from tools.cave_actions import action_report
        from tools.cave_directions import direction_report
        from tools.cave_timing import timing_checks, timing_report
        motion = CaveMotion()
    indexes = anchors()
    references, original, normalized, sweep = {}, {}, {}, {}
    cap = cv2.VideoCapture(str(video))
    try:
        fps = check_source(cap, video)
        stop = indexes[-1] + 16
        for i in range(int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) if sampling else stop):
            if not cap.grab():
                raise ValueError(f'录像提前结束于第 {i} 帧')
            if i < indexes[0] or (not sampling and not actions and i not in indexes and i % 3 == 0):
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError(f'缺少第 {i} 帧')
            # 采样实验包含终点之后的片尾。动作和默认双路回放沿用原来的截止帧。
            if sampling and i not in indexes:
                sweep[i] = (counter_patch(frame), panel_patch(frame))
            if i >= stop:
                continue
            if actions:
                motion.read(i, frame)
            if i % 3 == 0 and i not in indexes:
                continue
            # 三组不共用帧。另一路用客户端归一化尺寸，错开一帧检验读数的稳定性。
            if i in indexes:
                samples = references
            elif i % 3 == 1:
                if sampling:
                    original[i] = sweep[i]
                    continue
                samples = original
            else:
                samples = normalized
                frame = cv2.resize(frame, (960, 540), interpolation=cv2.INTER_LINEAR)
            samples[i] = (counter_patch(frame), panel_patch(frame))
    finally:
        cap.release()
    counters = np.stack([references[i][0] for i in indexes])
    panels = np.stack([references[i][1] for i in indexes])
    readings = _verify(counters, panels, original, fps, '原片')
    scaled = _verify(counters, panels, normalized, fps, '960×540')
    report = dict(area=AREA, simulation=True, source=video.name, readings=readings, normalized=scaled)
    if actions:
        report['actions'] = action_report(motion, readings, scaled, bindings)
        report['actions']['directions'] = direction_report(video, report['actions']['clips'])
        report['actions']['timing'] = timing_report(motion.samples, report['actions']['clips'])
        report['actions']['timing_checks'] = timing_checks(report['actions']['timing'])
    if sampling:
        report['sampling'] = sampling_report(counters, panels, sweep, fps)
    if output is not None:
        output.parent.mkdir(exist_ok=True, parents=True)
        with output.open('xb') as stream:
            np.savez_compressed(stream, counters=counters, panels=panels, frames=indexes)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--actions', action='store_true', help='从小地图和场景推断片段并离线模拟按键')
    parser.add_argument('--sampling', action='store_true', help='含片尾逐帧检查 39 种计数采样方案')
    parser.add_argument('--sim-bindings', type=Path, help='用指定的离线键位模拟能力、炮台交互和首次转向脉冲')
    parser.add_argument('--templates', type=Path, nargs='?', const=TEMPLATES)
    args = parser.parse_args()
    try:
        bindings = json.loads(args.sim_bindings.read_text('utf-8-sig')) if args.sim_bindings else None
        result = run(args.video, args.templates, actions=args.actions, bindings=bindings, sampling=args.sampling)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            write_json(args.report, result)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, cv2.error) as exc:
        parser.error(str(exc))
