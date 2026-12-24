"""只读比较 P3 跟跑在录制遮挡、降采样、掉帧和压缩下的变化。"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

import cv2

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tasks.pursuit_cave import CaveProgress, REPLAY
from tasks.pursuit_cave_forms import icon_image
from tasks.pursuit_cave_hud import read_forms
from tools.cave_landmarks import _frames
from tools.cave_stream import Reference, grade, occurrence, scan, stream_report
from tools.record_pursuit import write_json


def schedules(index):
    """严格排除建库相位。5 Hz 覆盖余下四个偏移，不因有意丢帧压缩时钟。"""
    phase = index % 3
    if not phase:
        return
    yield 'original', phase
    yield 'masked', index % 6
    yield 'masked_10hz', phase
    yield 'jpeg85', phase
    if index // 3 % 5 != 2:
        yield 'drop_one_in_five', phase


def disrupted(spans, samples, ids, row):
    """逐个中间样本注入一次异常。即使未达到多路时差标准，单路也不能跨过异常。"""
    report = {key: dict(checked=[], trials=0, completed=[])
              for key in ('pause', 'freeze', 'unknown', 'counter', 'scene')}
    offsets = {i: k for k, i in enumerate(ids)}
    for s in spans:
        reason, r = occurrence(s.number, row)
        if reason != 'ok':
            continue
        a, b = offsets[r['first']], offsets[r['last']]
        if a == 0 or b-a < 2:
            raise ValueError('可用中间帧不足')
        # 只截取已判定的穿越区间和两侧样本，使相邻片段的异常互不影响。
        window = samples[a-1:b+2]
        if [event.reason for event in scan([s], window)] != ['ok']:
            raise ValueError(f'片段 {s.number} 无法复现原始经过')
        for name, stats in report.items():
            stats['checked'].append(s.number)
            for k in range(2, b-a+1):
                altered = window.copy()
                ts, obs = window[k]
                if name == 'pause':
                    altered[k:] = [(t+.4, o) for t, o in window[k:]]
                elif name == 'freeze':
                    for pos in (k, k+1):
                        altered[pos] = window[pos][0], window[k-1][1]
                else:
                    field = {'unknown': 'form', 'counter': 'count', 'scene': 'position'}[name]
                    altered[k] = ts, replace(obs, **{field: None})
                stats['trials'] += 1
                if any(event.reason == 'ok' for event in scan([s], altered)):
                    stats['completed'].append([s.number, ids[a-1+k]])
    return report


def run(video):
    ref = Reference(video)
    progress, samples, ids = {}, {}, {}
    masked_pixels = 0
    for i, raw in _frames(video, lambda i: i % 3):
        frame = cv2.resize(raw, (960,540))
        form = read_forms(ref.icons, icon_image(frame)[None])[0]
        masked = frame.copy()
        masked[475:] = 0
        for key in schedules(i):
            case, phase = key
            if key not in progress:
                progress[key] = CaveProgress(ref.counters, ref.panels)
                samples[key], ids[key] = [], []
            image = frame
            if case == 'jpeg85':
                ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 85])
                if not ok:
                    raise ValueError('JPEG 编码失败')
                image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
            elif case in ('masked', 'masked_10hz'):
                image = masked
            ts = 7500 + i / REPLAY['fps']
            observation = ref.observe(image, progress[key], ts)
            if image is masked:
                masked_pixels += int(observation.form is not None)
                observation = replace(observation, form=form)
            samples[key].append((ts, observation))
            ids[key].append(i)
    streams, injections = {}, {}
    for key, seq in samples.items():
        case, phase = key
        row = stream_report(ref.spans, seq, ids[key])
        row.update(phase=phase, confirmed=progress[key].milestones.confirmed,
                   forms=sum(o.form is not None for _, o in seq))
        streams.setdefault(case, []).append(row)
        injections[f'{case}-{phase}'] = disrupted(ref.spans, seq, ids[key], row)
    summary = {}
    for case, rows in streams.items():
        statuses = {s.number: grade(s,rows) for s in ref.spans}
        common = [s.number for s in ref.spans if all(occurrence(s.number, r)[0] == 'ok' for r in rows)]
        summary[case] = dict(observed_in_all=common, passed=[n for n,v in statuses.items() if v=='ok'],
                             confirmed=[r['confirmed'] for r in rows], verdicts=statuses)
    return dict(simulation=True, source=video.name, summary=summary, streams=streams,
                injections=injections, forms_from_masked_pixels=masked_pixels)


def verify(result):
    expected = {n for n, (press, *_) in enumerate(REPLAY['simulated_keys'], 1)
                if REPLAY['stream_checks'][str(press)][0] == 'ok'}
    for case in ('original', 'masked_10hz'):
        if not expected or set(result['summary'][case]['passed']) != expected:
            raise ValueError(f'{case} 与手册已验收区间不同，详见本地报告')
    if any(40 != n for s in result['summary'].values() for n in s['confirmed']):
        raise ValueError('计数检查点未跑完，详见本地报告')
    if any(row['reverse'] for rows in result['streams'].values() for row in rows):
        raise ValueError('倒序画面出现完整经过，详见本地报告')
    if result['forms_from_masked_pixels'] or any(
            not r['trials'] or r['completed'] for v in result['injections'].values() for r in v.values()):
        raise ValueError('发生遮挡或中断误报，详见本地报告')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    options = parser.parse_args()
    cv2.setNumThreads(1)
    try:
        result = run(options.video)
        options.report.parent.mkdir(parents=True, exist_ok=True)
        write_json(options.report, result)
        counts = {case:len(data['passed']) for case, data in result['summary'].items()}
        print(json.dumps(counts))
        verify(result)
    except (ValueError, OSError, cv2.error) as exc:
        parser.error(str(exc))
