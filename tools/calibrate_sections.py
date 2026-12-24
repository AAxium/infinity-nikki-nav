"""在本机三行追寻界面上批量标定数字和地标，生成仅供复核的配置草稿。"""
import argparse
import json
import math
import os
from pathlib import Path
import sys

import cv2

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.reference_frame import load_reference
from tasks.pursuit import KNOWLEDGE, ROUTES
from tasks.pursuit_sections import SectionReader
from tasks.pursuit_trial import MAP, OBJECTIVE, NODES, LOCAL
from tasks.visual_flow import Markers
from tools.record_pursuit import write_json


# 仅对应 BV1mBDYBAELq 原片。时间使用原片秒数，区间右端不含。
# 这些线索仍在复核页显示，不能当成主动输入导入路线。
EXCLUDED_VIDEO_WINDOWS = {
    3: ((28.4, 28.7, '洞内转向'), (51.6, 52.4, '接近垂绳并变小'),
        (53.3, 58.3, '沿第一根垂绳攀爬'), (67.0, 67.8, '沿第二根垂绳攀爬'),
        (90.0, 90.5, '洞道上坡'), (94.8, 95.1, '进入灯笼洞道'),
        (138.7, 139.5, '登岸后平跑'), (170.4, 170.7, '地面清怪'),
        (187.7, 188.2, '跨岩缝后续上升，缺少独立起跳证据'),
        (189.9, 190.2, '岩台平跑'), (197.8, 200.0, '沿第三根垂绳攀爬'),
        (208.3, 208.8, '经过锚点'), (240.8, 241.1, '涉水前进'),
        (244.4, 244.7, '荷叶区起跳时序冲突')),
    6: ((10.3, 10.7, '织梦网弹升'), (16.0, 16.3, '下灰石转向'),
        (17.7, 18.0, '沿坡跑向蓝花'), (85.8, 86.1, '织梦网弹升')),
    9: ((4052 / 30, 4352 / 30, '提前展示的后段插片'),),
    12: ((125.3, 125.6, '地面踢击'), (137.1, 137.2, '站在浮云上')),
    16: ((27.6, 27.7, '站立切换按键栏'), (33.1, 33.2, '已落地沿屋脊跑动')),
}


def add_video_steps(spec, evidence, links):
    """只把人工复核的事件落到本机地标。视频不提供键位、鼠标量或按住时长。"""
    area = spec['area']
    part = int(KNOWLEDGE['routes'][area]['replay']['url'].split('?p=')[1])
    if (evidence.get('draft') is not True or evidence.get('area') != area
            or evidence.get('source') != f'BV1mBDYBAELq_p{part}.mp4'):
        raise ValueError('动作报告与标定分区不一致')
    events = evidence['events']
    previous = {}
    for section, path, first, last, event_id, action, direction in links:
        i, n = int(section)-1, int(event_id)
        if not 0 <= i < len(spec['sections']) or path not in ('steps', 'back', 'recover'):
            raise ValueError('请指定路段编号和 steps、back 或 recover')
        if first == last or any(k not in spec['landmarks'] for k in (first, last)):
            raise ValueError('动作前后需要不同的已标定地标')
        if not 1 <= n <= len(events) or events[n-1]['id'] != n:
            raise ValueError('未找到已复核的事件编号')
        event = events[n-1]
        if direction not in ('W', 'A', 'S', 'D', '-'):
            raise ValueError('方向应为 W/A/S/D 或原地 -')
        steps = spec['sections'][i].setdefault(path, [])
        if steps and first not in steps[-1]['after']:
            raise ValueError('与上一步地标不衔接')
        if (not math.isfinite(event['start']) or event['start'] < 0
                or event['start'] <= previous.get((i, path), -1)):
            raise ValueError('同一路径的动作须按原片时间递增')
        end = event.get('end', event['start'])
        if not math.isfinite(end) or end < event['start']:
            raise ValueError('动作结束时间无效')
        for begin, stop, reason in EXCLUDED_VIDEO_WINDOWS.get(part, ()):
            if event['start'] < stop and end >= begin:
                raise ValueError(f'P{part} 事件 {n} 与{reason}重合，不能作为主动输入')
        previous[i, path] = event['start']
        step = dict(action=action, before=[first], after=[last], timeout=1.2,
                    evidence=dict(source=evidence['source'], id=n, second=event['start'], kind=event['kind']))
        if direction != '-':
            step['direction'] = direction
        if action == 'glide' and event['kind'] == 'glide' and '飞花滑翔' in ROUTES[area]:
            step['ability'] = '飞花滑翔'
            step['before'].append(spec['equipped'].setdefault('飞花滑翔', 'equipped/飞花滑翔'))
        elif action != 'jump' or event['kind'] not in ('rise', 'jump'):
            raise ValueError('事件不支持该动作')
        steps.append(step)


def add_walks(spec, recording, walks):
    """只提取同一可信段内两个保留帧之间的折线。回程也必须单独录制。"""
    if not recording.get('draft') or recording.get('area') != spec['area'] or not recording['navigation']:
        raise ValueError('需要相同分区且含底图信息的录制草稿')
    spec['navigation'] = recording['navigation']
    for section, path, start, end, first, last in walks:
        i, a, b = int(section)-1, int(first), int(last)
        if not 0 <= i < len(spec['sections']) or path not in ('steps', 'back', 'recover'):
            raise ValueError('请指定路段编号和 steps、back 或 recover')
        if start == end or any(name not in spec['landmarks'] for name in (start, end)):
            raise ValueError('平地路线前后需要不同的已标定地标')
        for segment in recording['segments']:
            ids = segment['frames']
            if a < b and a in ids and b in ids:
                points = segment['points'][ids.index(a):ids.index(b)+1]
                spec['sections'][i].setdefault(path, []).append(
                    dict(action='navigate', before=[start], after=[end], points=points))
                break
        else:
            raise ValueError('起止帧必须在同一段内顺序出现，必要时重新分析并用 --pin 保留')


def calibrate(path, area, capacities, samples, landmarks, *, village=False, recording=None, walks=(),
              evidence=None, video_steps=(), count_variants=(), blocked=()):
    if area not in ROUTES or len(capacities) != 3 or min(capacities) < 1 or sum(capacities) != 40:
        raise ValueError('本工具适用于三行、上限合计 40 的分区')
    if not samples:
        raise ValueError('请指定已确认进度的截图')
    if village:
        if area != '蒂多尼村' or tuple(capacities) != (14, 16, 10):
            raise ValueError('本地试跑地标仅适用于已核对的蒂多尼村布局')
        landmarks = [*landmarks, *((name, LOCAL/'village'/f'{name}.png', *node.landmark)
                                   for name, node in NODES['village'].items())]
    spec = dict(area=area, trial_vision=True, hud='hud', start='start', finish='finish',
                landmarks={}, blocked=[], equipped={}, unlocked={},
                sections=[dict(capacity=cap, steps=[], back=[]) for cap in capacities])
    marks = {}
    checks = []
    for file, *counts in samples:
        values = tuple(map(int, counts))
        if len(values) != 3 or any(not 0 <= v <= cap for v, cap in zip(values, capacities)):
            raise ValueError(f'三段读数超出范围 {file}')
        ref = os.path.relpath(file, path.parent)
        marks.setdefault('hud', [ref, *OBJECTIVE])
        marks.setdefault(f'count/{sum(values)}', [ref, 473, 103, 38, 16])
        for j, n in enumerate(values):
            marks.setdefault(f'part/{j+1}/{n}', [ref, 118, 182+10*j, 27, 10])
        checks.append((file, values))
    for index, (file, count) in enumerate(count_variants, 1):
        base = f'count/{int(count)}'
        if base not in marks:
            raise ValueError('先用 --sample 提供相同总数的原始样本')
        marks[f'{base}@{index}'] = [os.path.relpath(file, path.parent), *marks[base][1:]]
    for index, (file, x, y, w, h) in enumerate(blocked):
        key = f'blocked/{index}'
        marks[key] = [os.path.relpath(file, path.parent), *map(int, (x, y, w, h))]
        spec['blocked'].append(key)
    for name, file, x, y, w, h in landmarks:
        if name in marks or name == 'finish' or '/' in name:
            raise ValueError(f'地标名称重复或无效 {name}')
        ref = os.path.relpath(file, path.parent)
        marks[name] = [ref, *map(int, (x, y, w, h))]
        marks[f'map/{name}'] = [ref, *MAP]
        spec['landmarks'][name] = f'map/{name}'
    reader = SectionReader(spec, Markers(path.parent, marks), scan_only=True)
    for file, expected in checks:
        if reader.scan(load_reference(file))['parts'] != expected:
            raise ValueError(f'样本读数不一致 {file}')
    for file, count in count_variants:
        if reader.scan(load_reference(file))['total'] != int(count):
            raise ValueError(f'计数补充样本读数不一致 {file}')
    if walks:
        if recording is None:
            raise ValueError('提取平地折线需要 --recording')
        add_walks(spec, json.loads(recording.read_text(encoding='utf-8-sig')), walks)
    if video_steps:
        if evidence is None:
            raise ValueError('绑定视频动作需要 --evidence')
        add_video_steps(spec, json.loads(evidence.read_text(encoding='utf-8-sig')), video_steps)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, dict(draft=True, markers=marks, pursuit=spec))
    return reader.missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--area', required=True, choices=ROUTES)
    parser.add_argument('--capacities', required=True, nargs=3, type=int)
    parser.add_argument('--sample', action='append', required=True, nargs=4, metavar=('PNG','I','II','III'))
    parser.add_argument('--count-variant', action='append', default=[], nargs=2, metavar=('PNG','TOTAL'))
    parser.add_argument('--blocked', action='append', default=[], nargs=5, metavar=('PNG','X','Y','W','H'))
    parser.add_argument('--landmark', action='append', default=[], nargs=6,
                        metavar=('NAME','PNG','X','Y','W','H'))
    parser.add_argument('--village-local', action='store_true', help='复用本机试跑的五个蒂多尼村地标')
    parser.add_argument('--recording', type=Path, help='只读录制生成的 draft.json')
    parser.add_argument('--walk', action='append', default=[], nargs=6,
                        metavar=('SECTION','PATH','FROM','TO','FIRST','LAST'))
    parser.add_argument('--evidence', type=Path, help='infer_pursuit 生成的同区动作报告')
    parser.add_argument('--video-step', action='append', default=[], nargs=7,
                        metavar=('SECTION','PATH','FROM','TO','EVENT','ACTION','DIRECTION'),
                        help='只绑定已对照原片和本机地标的 jump/glide，方向 W/A/S/D 或原地 -')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        missing = calibrate(args.out, args.area, args.capacities, args.sample, args.landmark,
                            village=args.village_local, recording=args.recording, walks=args.walk,
                            evidence=args.evidence, video_steps=args.video_step,
                            count_variants=args.count_variant, blocked=args.blocked)
    except (KeyError, OSError, TypeError, ValueError, cv2.error) as exc:
        parser.error(str(exc))
    print(f'已生成不可执行的草稿 {args.out}')
    print('待补的数字模板', json.dumps(missing))


if __name__ == '__main__':
    main()
