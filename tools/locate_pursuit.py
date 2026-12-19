"""用攻略录像建立索引，输出只读跟跑提示或复核匹配精度。"""
import argparse
import json
import math
from pathlib import Path
import sys

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.reference_frame import load_source
from tasks.pursuit_replay import (MAP_LAYOUTS, RouteMotion, CounterReader, Milestones, ReplayLocator,
                                  consistent_progress, counter_patch, map_signature, signature)


def frames(path, start, stop, hz, offset=0):
    if path.is_dir():
        files = sorted(path.glob('*.png'))
        timing = path / 'timestamps.json'
        times = (json.loads(timing.read_text('utf8')) if timing.exists()
                 else [i / 20 for i in range(len(files))])
        if (len(files) != len(times) or not times
                or any(type(t) not in (float, int) or not math.isfinite(t) or t < 0 for t in times)
                or any(a >= b for a, b in zip(times, times[1:]))):
            raise ValueError('录像帧与时间记录不一致')
        previous = -1
        for t, file in zip(times, files):
            t -= times[0]
            if stop is not None and t > stop:
                break
            tick = round((t - offset) * hz)
            if t >= start and tick > previous:
                previous = tick
                yield t, load_source(file)
        return
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not cap.isOpened() or fps < hz:
            raise ValueError(f'无法读取录像或帧率不足 {path}')
        i = 0
        while cap.grab():
            t = i / fps
            if stop is not None and t > stop:
                break
            if t >= start and i == round(round((t - offset) * hz) * fps / hz + offset * fps):
                ok, frame = cap.retrieve()
                if not ok:
                    raise ValueError(f'第 {i} 帧读取失败')
                yield t, frame
            i += 1
    finally:
        cap.release()


def describe_match(t, match, motion=None, checkpoint=None):
    row = {'video_s': round(t, 3), 'state': 'lost'}
    if match:
        row.update(state='matched' if match.target else 'gap', reference_s=match.second,
                   segment=match.segment, scene=match.scene, expected=match.target,
                   score=round(match.score, 3))
    if checkpoint is not None:
        replay, count = checkpoint
        if match and match.target and not consistent_progress(replay, count, match.second):
            row = {'video_s': row['video_s'], 'state': 'conflict'}
        row['last_checkpoint'] = count
    if motion is not None:
        row['motion'] = motion.observe(match if row['state'] == 'matched' else None)
        if row['motion'] == 'backtracking':
            row['expected'] = None
    return row


def main():
    routes = json.loads((ROOT / 'routes/pursuit.json').read_text(encoding='utf8'))['routes']
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--area', default='纪念山地', choices=routes)
    parser.add_argument('--video', type=Path, help='待定位录像或 --record 生成的 PNG 目录，省略时用参考片错帧自检')
    parser.add_argument('--reference', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--counter', action='store_true', help='从完整录像起点依序核对各组累计读数')
    parser.add_argument('--minimap', action='store_true', help='用标准或放大小地图匹配参考片，要求北向固定')
    args = parser.parse_args()
    if args.counter and args.area not in ('纪念山地', '花田民居', '花焰群岛遗迹区', '落石谷'):
        parser.error('当前计数支持纪念山地、花田民居、花焰群岛遗迹区和落石谷')
    replay = routes[args.area]['replay']
    part = int(replay['url'].split('?p=')[1])
    ref = args.reference or ROOT / f'cache/pursuit/BV1mBDYBAELq_p{part}.mp4'
    start, stop = replay['start'], replay['groups'][-1]['observed']
    refs, templates = [], {}
    anchors = {round(g['observed'] * 10): g['last'] for g in replay['groups']}
    # The overlay at 10 s obscures the zero on the island recording.
    zero = 11 if args.area == '花焰群岛遗迹区' else start
    anchors[round(zero * 10)] = 0
    for t, frame in frames(ref, start, stop, 10):
        vector = map_signature(frame, MAP_LAYOUTS[0]) if args.minimap else signature(frame)
        refs.append((t, vector))
        if args.counter and round(t * 10) in anchors:
            templates[anchors[round(t * 10)]] = counter_patch(frame)
    if not refs or refs[-1][0] < stop - .11:
        parser.error('参考录像未覆盖路线')
    locator = ReplayLocator(replay, refs, minimap=args.minimap)
    # 落石谷 35/40 只持续两帧。保留连续两帧确认，单独提高采样率。
    valley = args.counter and args.area == '落石谷'
    rate = 30 if valley else (10 if args.counter else 2)
    source = (frames(args.video, 0, None, rate) if args.video
              else frames(ref, start, stop, rate, 1 / 30))
    motion = RouteMotion()
    rows, checkpoints = [], []
    if args.counter:
        if len(templates) != len(anchors):
            parser.error('计数模板不完整')
        reader = CounterReader(templates)
        progress = Milestones(replay['groups'])
    last_sample = last_map = last_counter = None
    for t, frame in source:
        if last_sample is not None and t - last_sample > 1.5 / rate:
            locator.reset()
            motion.observe(None)
            if args.counter:
                reader.previous = None
        last_sample = t
        if args.counter and (last_counter is None or t - last_counter >= .15
                             or (valley and progress.expected == 35)):
            last_counter = t
            if progress.update(reader.read(counter_patch(frame))):
                checkpoints.append({'video_s': round(t, 3), 'count': progress.confirmed})
        # 自检场景仍避开 10 Hz 建库帧。
        if valley and not args.video and abs(t * 10 - round(t * 10)) < .15:
            continue
        if last_map is not None and t - last_map < .45:
            continue
        last_map = t
        m = locator.locate(frame)
        checkpoint = (replay, progress.confirmed) if args.counter else None
        rows.append(describe_match(t, m, motion if args.minimap else None, checkpoint))
    if not rows:
        parser.error('录像没有可用帧')
    hits = [r for r in rows if r['state'] == 'matched']
    summary = dict(area=args.area, mode="minimap" if args.minimap else "scene", samples=len(rows), matched=len(hits),
                   gaps=sum(r['state'] == 'gap' for r in rows))
    if args.minimap:
        summary['backtracking_samples'] = sum(r['motion'] == 'backtracking' for r in hits)
    if not args.video:
        summary['errors_over_1s'] = sum(abs(r['video_s'] - r['reference_s']) > 1 for r in hits)
    if args.counter:
        summary.update(conflicts=sum(r['state'] == 'conflict' for r in rows), checkpoints=checkpoints, next_required=progress.expected)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open('x', encoding='utf8') as out:
            json.dump(dict(summary=summary, frames=rows), out, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
