"""在本机三行追寻界面上批量标定数字和地标，生成仅供复核的配置草稿。"""
import argparse
import json
import os
from pathlib import Path
import sys

import cv2

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.reference_frame import load_reference
from tasks.pursuit import ROUTES
from tasks.pursuit_sections import SectionReader
from tasks.pursuit_trial import MAP, OBJECTIVE, NODES, LOCAL
from tasks.visual_flow import Markers
from tools.record_pursuit import write_json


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


def calibrate(path, area, capacities, samples, landmarks, *, village=False, recording=None, walks=()):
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
    if walks:
        if recording is None:
            raise ValueError('提取平地折线需要 --recording')
        add_walks(spec, json.loads(recording.read_text(encoding='utf-8-sig')), walks)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, dict(draft=True, markers=marks, pursuit=spec))
    return reader.missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--area', required=True, choices=ROUTES)
    parser.add_argument('--capacities', required=True, nargs=3, type=int)
    parser.add_argument('--sample', action='append', required=True, nargs=4, metavar=('PNG','I','II','III'))
    parser.add_argument('--landmark', action='append', default=[], nargs=6,
                        metavar=('NAME','PNG','X','Y','W','H'))
    parser.add_argument('--village-local', action='store_true', help='复用本机试跑的五个蒂多尼村地标')
    parser.add_argument('--recording', type=Path, help='只读录制生成的 draft.json')
    parser.add_argument('--walk', action='append', default=[], nargs=6,
                        metavar=('SECTION','PATH','FROM','TO','FIRST','LAST'))
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        missing = calibrate(args.out, args.area, args.capacities, args.sample, args.landmark,
                            village=args.village_local, recording=args.recording, walks=args.walk)
    except (KeyError, OSError, TypeError, ValueError, cv2.error) as exc:
        parser.error(str(exc))
    print(f'已生成不可执行的草稿 {args.out}')
    print('待补的数字模板', json.dumps(missing))


if __name__ == '__main__':
    main()
