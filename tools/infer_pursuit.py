"""从本机 BV1mBDYBAELq 原片提取候选动作，输出只读复核报告。"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import cv2

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tasks.pursuit import KNOWLEDGE
from tasks.pursuit_inference import ActionReader, events, map_motion
from tools.locate_pursuit import frames
from tools.record_pursuit import simplify, write_json

ROUTES = KNOWLEDGE['routes']


def source(root, area):
    part = int(ROUTES[area]['replay']['url'].split('?p=')[1])
    return root / f'BV1mBDYBAELq_p{part}.mp4'


def template(root, area, second, box):
    cap = cv2.VideoCapture(str(source(root, area)))
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, second * 1000)
        ok, frame = cap.read()
        if not ok or frame.shape[:2] != (480, 852):
            raise ValueError(f'缺少 {area} 的 852×480 图标参考片')
        x, y, w, h = box
        return cv2.cvtColor(frame[y:y+h, x:x+w], cv2.COLOR_BGR2GRAY)
    finally:
        cap.release()


def analyze(area, path, reader):
    replay = ROUTES[area]['replay']
    groups, hz = replay['groups'], replay['hz']
    # 落石谷 7.5 秒已进入挑战，第一块岩石的起跳早于小地图轨迹。
    # 只延长画面分析，不能向前补造坐标。
    start = 7.5 if area == '落石谷' else replay['start']
    end = groups[-1]['observed']
    reader.reset()
    samples = [reader.read(t, frame) for t, frame in frames(path, start, end, 10)]
    if not samples or samples[0]['t'] > start + .05 or samples[-1]['t'] < end - .05:
        raise ValueError(f'{area} 攻略片未覆盖全部结晶组')
    segments = []
    for track in replay['tracks']:
        points = list(zip(track[1::2], track[2::2]))
        legs = map_motion(track, hz, simplify(points, 1.3))
        segments.append(dict(start=track[0]/hz, end=(track[0]+len(points)-1)/hz, legs=legs))
    actions = events(samples)
    for i, row in enumerate(actions, 1):
        row['id'] = i
        row['segment'] = next((n for n, s in enumerate(segments, 1)
                               if s['start'] <= row['start'] and row['end'] <= s['end']), None)
        group = next(g for g in groups if row['start'] <= g['observed'])
        row['target'] = group['last']
        row['scene'] = group['scene']
    return dict(draft=True, area=area, source=path.name, hz=10, start=start, end=end,
                events=actions, segments=segments,
                groups=groups)


def review(folder, root):
    """把各区事件和计数分组关联到本地原片，避免把待核对的上升自动当成按键。"""
    index = json.loads((folder / 'index.json').read_text('utf8'))
    reports = []
    for area in index:
        video = source(root, area)
        report = json.loads((folder / (video.stem + '.json')).read_text('utf8'))
        if report['area'] != area or report['source'] != video.name or not video.is_file():
            raise ValueError(f'{area} 视频和报告不一致')
        report['video'] = video.resolve().as_uri()
        reports.append(report)
    template = Path(__file__).resolve().parents[1] / 'routes/pursuit_actions.html'
    data = json.dumps(reports, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')
    with (folder / 'index.html').open('x', encoding='utf8') as out:
        out.write(template.read_text('utf8').replace('/*DATA*/[]', data))


def export_cues(folder, output):
    """打包离线地图时间线，只导出来源分 P、类型与时间，事件编号由原始顺序决定。"""
    result = {}
    for area, info in ROUTES.items():
        path = source(folder, area).with_suffix('.json')
        report = json.loads(path.read_text('utf8'))
        if (report['area'] != area or report['source'] != path.with_suffix('.mp4').name
                or report['groups'] != info['replay']['groups']):
            raise ValueError(f'{area} 动作报告与当前分组或原片不一致')
        rows = []
        for i, event in enumerate(report['events'], 1):
            if event['id'] != i:
                raise ValueError(f'{area} 事件编号不连续')
            rows.append([event['kind'], event['start'], event['end']])
        result[area] = dict(part=int(info['replay']['url'].split('?p=')[1]), events=rows)
    text = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    with output.open('x', encoding='utf8') as out:
        out.write(text.replace('],["', '],\n["') + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path('cache/pursuit'), help='攻略分 P 目录')
    parser.add_argument('--out', type=Path, required=True, help='新报告目录')
    parser.add_argument('--area', choices=ROUTES, action='append', help='可重复，默认全部分区')
    args = parser.parse_args()
    cv2.setNumThreads(1)
    areas = list(dict.fromkeys(args.area or ROUTES))
    try:
        jump = template(args.source, '蒂多尼村', 28.5, (742, 433, 24, 27))
        flower = None
        if any('飞花滑翔' in ROUTES[a]['abilities'] for a in areas):
            flower = template(args.source, '落石谷', 21, (31, 422, 27, 29))
        args.out.mkdir(parents=True, exist_ok=False)
        summary = {}
        for area in areas:
            reader = ActionReader(jump, flower if '飞花滑翔' in ROUTES[area]['abilities'] else None)
            path = source(args.source, area)
            draft = analyze(area, path, reader)
            filename = path.stem + '.json'
            write_json(args.out / filename, draft)
            counts = Counter(row['kind'] for row in draft['events'])
            summary[area] = dict(file=filename, groups=len(draft['groups']),
                                 legs=sum(len(s['legs']) for s in draft['segments']), **counts)
            print(area, summary[area], flush=True)
        write_json(args.out / 'index.json', summary)
        review(args.out, args.source)
        if len(areas) == len(ROUTES):
            export_cues(args.out, args.out / 'pursuit_cues.json')
    except (OSError, ValueError, cv2.error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
