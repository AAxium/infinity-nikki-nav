"""对 P3 完整录像或本地录制帧复核方向片段。所有判断只读，报告不含可执行按键。"""
import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

import cv2
import numpy as np

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.reference_frame import load_reference
from tasks.pursuit import read_timing
from tasks.pursuit_cave import COUNTS, REPLAY, CaveProgress, anchors, panel_patch
from tasks.pursuit_cave_forms import TEMPLATES, icon_image, load_rows, masked_digest, save_icons
from tasks.pursuit_cave_hud import FORM_REFS, read_forms
from tasks.pursuit_cave_landmarks import features
from tasks.pursuit_cave_stream import Observation, SceneIndex, Span, Traversal
from tasks.pursuit_replay import counter_patch, reference_canvas
from tools.cave_landmarks import _frames
from tools.record_pursuit import write_json


def tracks():
    # 地图采样 5 Hz，视频 30 Hz。保持断轨，尤其不能在炮台消失期间插值。
    step = REPLAY['fps'] // REPLAY['hz']
    return [(t[0]*step, (t[0] + len(t)//2 - 1)*step) for t in REPLAY['tracks']]


def candidate_spans(forms):
    """只使用推断相位和已经过独立方向复核的片段，保留未入选的原因。"""
    spans, rejected = [], {}
    limits = REPLAY['confirmed_frames']
    keys = REPLAY['simulated_keys']
    for j, (key, last) in enumerate(zip(keys, REPLAY['clip_ends'], strict=True), 1):
        press, release, _, _ = key
        first = press - 1
        if (first % 3 or last % 3 or not first < release or not -3 <= release - last <= 1):
            raise ValueError(f'第 {j} 段与复核用的原始帧不符')
        votes = REPLAY['direction_support'].get(str(press))
        if votes is None:
            rejected[j] = 'rope'
        elif votes < 2:
            rejected[j] = 'direction'
        elif not any(lo <= first and last <= hi for lo, hi in tracks()):
            rejected[j] = 'track'
        else:
            count = next((n for n, m in zip(COUNTS, COUNTS[1:])
                          if limits[str(n)] <= first and last < limits[str(m)]), None)
            states = {forms.get(i) for i in range(first, last+1, 3)}
            if count is None:
                rejected[j] = 'boundary'
            elif len(states) != 1 or None in states:
                rejected[j] = 'reference_form'
            else:
                spans.append(Span(j, first, last, count, states.pop()))
    return spans, rejected


class Reference:
    def __init__(self, video):
        labels = [i for lo, hi in tracks() for i in range(lo, hi+1, 3)]
        needed = set(labels)
        if not set(anchors()).union(FORM_REFS) <= needed or any(i % 3 for i in labels):
            raise ValueError('计数或能力参考帧不在独立推断相位内')
        hud, counters, panels, scenes, maps = {}, [], [], [], []
        for i, frame in _frames(video, needed.__contains__):
            scene, tile = features(frame)
            scenes.append(scene)
            maps.append(tile)
            hud[i] = icon_image(frame)
            if i in anchors():
                counters.append(counter_patch(frame))
                panels.append(panel_patch(frame))
        self.index = SceneIndex(labels, np.stack(scenes), np.stack(maps))
        self.counters, self.panels = np.stack(counters), np.stack(panels)
        self.icons = np.stack([hud[i] for i in FORM_REFS])
        forms = read_forms(self.icons, np.stack(list(hud.values())))
        self.spans, self.rejected = candidate_spans(dict(zip(hud, forms)))

    def observe(self, frame, progress, timestamp):
        image = reference_canvas(frame)
        progress.observe(counter_patch(image), panel_patch(image), timestamp, check_current=True)
        count = progress.visible if progress.visible == progress.milestones.confirmed else None
        position = self.index.locate(*features(image))
        form = read_forms(self.icons, icon_image(image)[None])[0]
        return Observation(position, count, form)


def scan(spans, samples):
    """输入只有时间戳和画面识别结果。直到结束都看不到原片的实际帧号。"""
    tracker = Traversal(spans)
    receipts = []
    for timestamp, sample in samples:
        event = tracker.observe(sample, timestamp)
        if event is not None:
            receipts.append(event)
    tail = tracker.finish()
    if tail is not None:
        receipts.append(tail)
    return receipts


def stream_report(spans, samples, frame_ids):
    if len(samples) != len(frame_ids) or not samples:
        raise ValueError('复核样本与帧序号不符')
    results = scan(spans, samples)
    # 倒序沿用每幅画面已读出的计数和形态，保留递增的时钟，不能借计数倒退蒙混过关。
    reverse = scan(spans, ((stamp, obs) for (stamp, _), (_, obs) in zip(samples, reversed(samples))))
    return dict(samples=len(samples), located=sum(s.position is not None for _, s in samples),
                attempts=[dict(number=r.number, first=frame_ids[r.first], last=frame_ids[r.last],
                               reason=r.reason) for r in results],
                reverse=[r.number for r in reverse if r.reason == 'ok'])


def occurrence(number, row):
    """单路仅接受一次独立经过。相同片段有多次尝试时不能从中择优。"""
    if number in row['reverse']:
        return 'reverse', None
    trials = [r for r in row['attempts'] if r['number'] == number]
    if not trials:
        return 'start', None
    if len(trials) > 1:
        return 'repeated', None
    return trials[0]['reason'], trials[0]


def grade(span, streams):
    """判分时才对照原片，不能挑最接近期望时间的一次命中。"""
    if not streams:
        raise ValueError('没有完整回放结果')
    found = []
    for stream in streams:
        reason, event = occurrence(span.number, stream)
        if reason != 'ok':
            return reason
        found.append(event)
    # 先查所有绝对偏差，避免起点的路间差异掩盖终点超时。
    if any(abs(r['first'] - span.first) > 3 or abs(r['last'] - span.last) > 3 for r in found):
        return 'timing'
    for key in ('first', 'last'):
        frames = [r[key] for r in found]
        if max(frames) - min(frames) > 3:
            return 'spread'
    return 'ok'


def manual_checks(verdicts, streams):
    """按原始方向片段排序。成功附最晚验证帧，失败附最早可回看的问题帧。"""
    checks = {}
    for number, code in sorted(verdicts.items()):
        groups = [[r for r in s['attempts'] if r['number'] == number] for s in streams]
        press, _, _, _ = REPLAY['simulated_keys'][number-1]
        end = REPLAY['clip_ends'][number-1]
        if code == 'ok':
            if len(groups) != 4 or not all(len(g)==1 and g[0]['reason']=='ok' for g in groups):
                raise ValueError(f'方向片段 {number} 没有四路独立证据')
            proof = [max(g[0][k] for g in groups) for k in ('first', 'last')]
        elif code == 'repeated':
            proof = [g[1]['first'] for g in groups if len(g)>1]
        elif code in ('timing', 'spread'):
            proof = [r[k] for g in groups for r in g for k, target in (('first', press-1), ('last', end))
                     if abs(r[k]-target)>3 or code=='spread']
        else:
            proof = [r['last'] for g in groups for r in g if r['reason']==code]
        checks[str(press)] = [code, *(proof if code=='ok' else sorted(proof)[:1])]
    return checks


def validate(video, reference):
    sizes = ('852x480', '960x540')
    keys = [(s, phase) for s in sizes for phase in (1, 2)]
    guides = {k: CaveProgress(reference.counters, reference.panels) for k in keys}
    samples = {k: [] for k in keys}
    frame_ids, checkpoints = {k: [] for k in keys}, {k: [] for k in keys}
    for i, src in _frames(video, lambda i: i % 3):
        for size, image in zip(sizes, (src, cv2.resize(src, (960, 540)))):
            k = size, i % 3
            guide = guides[k]
            before = guide.milestones.confirmed
            stamp = 30_000. + len(samples[k]) * (.087 if k[1] == 1 else .133)
            obs = reference.observe(image, guide, stamp)
            samples[k].append((stamp, obs))
            frame_ids[k].append(i)
            if guide.milestones.confirmed != before:
                checkpoints[k].append([guide.milestones.confirmed, i])
    streams = []
    for k in keys:
        if [v for v, _ in checkpoints[k]] != list(COUNTS) or len(samples[k]) != 2582:
            raise ValueError(f'{k} 全片计数或采样不完整')
        result = stream_report(reference.spans, samples[k], frame_ids[k])
        streams.append(dict(result, size=k[0], phase=k[1], counts=checkpoints[k]))
    verdicts = dict(reference.rejected)
    for span in reference.spans:
        verdicts[span.number] = grade(span, streams)
    return dict(simulation=True, scope='four_streams', source=video.name, streams=streams,
                stream_checks=manual_checks(verdicts, streams),
                spans=[asdict(s) for s in reference.spans], verdicts=dict(sorted(verdicts.items())))


def recording(directory, reference):
    """读取项目已有的只读录制目录，不能复用原片时间或跳过缺失的起点。"""
    images = sorted(directory.glob('*.png'))
    if not images or any(f.name != f'{i:05d}.png' for i, f in enumerate(images)):
        raise ValueError('请选择从 00000.png 开始且没有缺帧的录制目录')
    times = read_timing(directory, len(images))
    guide = CaveProgress(reference.counters, reference.panels)
    forms = load_rows(directory, reference.icons, times)
    observations, checkpoints = [], []
    masked = 0
    for i, (path, ts) in enumerate(zip(images, times)):
        image = load_reference(path)
        previous = guide.milestones.confirmed
        obs = reference.observe(image, guide, ts)
        if guide.milestones.confirmed != previous:
            checkpoints.append(dict(frame=i, seconds=ts, count=guide.milestones.confirmed))
        if forms is not None:
            if masked_digest(image) != forms[i]['digest']:
                raise ValueError(f'第 {i} 帧与形态记录的校验值不符')
            obs = replace(obs, form=forms[i]['form'])
        elif not image[475:].any():
            # 旧录制的手柄图标已被遮住。即使分类器将来改变也不能从黑块补判。
            masked += 1
            obs = replace(obs, form=None)
        observations.append((ts, obs))
    row = stream_report(reference.spans, observations, range(len(images)))
    once = [s.number for s in reference.spans if occurrence(s.number, row)[0] == 'ok']
    return dict(simulation=True, scope='single_recording', source='local_frames',
                form_source='capture' if forms is not None else 'masked' if masked == len(images) else 'pixels',
                masked_without_form=masked, checkpoints=checkpoints, observed_once=once,
                form_readings=sum(s.form is not None for _, s in observations),
                confirmed=guide.milestones.confirmed, missing=guide.milestones.expected,
                **row)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path, help='本地 P3 攻略原片')
    parser.add_argument('--report', type=Path)
    parser.add_argument('--frames', type=Path, help='另查本地只读录制目录，含 PNG 和 timestamps.json')
    parser.add_argument('--forms', type=Path, nargs='?', const=TEMPLATES, help='通过回放后导出本机形态参考模板')
    args = parser.parse_args()
    cv2.setNumThreads(1)
    try:
        if args.frames and args.forms:
            raise ValueError('请用完整 P3 复测生成形态模板')
        ref = Reference(args.video)
        report = recording(args.frames, ref) if args.frames else validate(args.video, ref)
        if args.forms:
            if report['stream_checks'] != REPLAY['stream_checks']:
                raise ValueError('整片结果与已验收版本不同，未写入形态模板')
            save_icons(args.forms, ref.icons)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            write_json(args.report, report)
        print(json.dumps(report.get('verdicts', report), ensure_ascii=False))
    except (ValueError, OSError, cv2.error) as exc:
        parser.error(str(exc))
