"""从实拍素材离线提取试跑地标。不会连接游戏，也不会导入动作脚本。"""

import argparse
from pathlib import Path
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.reference_frame import load_reference
from tasks.pursuit_trial import LOCAL, TrialViews, regions


def extract(name, frame):
    result = np.zeros_like(frame)
    for x, y, w, h in regions(name):
        result[y:y+h, x:x+w] = frame[y:y+h, x:x+w]
    return result


def build(output, *, village=None, valley=None):
    sources = {}
    if village:
        uphill, sideways, forward = village
        sources['village'] = dict(start=uphill / '0.png', slope=uphill / 'end.png',
                                  side=sideways / '0.png', fence=sideways / 'end.png',
                                  lamp=forward / 'end.png')
    if valley:
        sources['valley'] = dict(zip(('takeoff', 'net', 'invite', 'platform', 'three'), valley, strict=True))
    refs = {name: extract(name, load_reference(path))
            for paths in sources.values() for name, path in paths.items()}
    views = TrialViews(refs)
    for paths in sources.values():
        for name, path in paths.items():
            if name != 'invite':
                frame = load_reference(path)
                views.check(frame)
                if views.identify(frame) != name:
                    raise ValueError(f'实拍地标不唯一：{name}')
    if village:
        frame = load_reference(forward / '0.png')
        views.check(frame)
        if views.identify(frame) != 'fence':
            raise ValueError('木栏横移终点与前进起点没有衔接')
    output.mkdir(parents=True, exist_ok=False)
    for area, paths in sources.items():
        (output / area).mkdir()
        for name in paths:
            ok, data = cv2.imencode('.png', refs[name])
            if not ok:
                raise ValueError(f'无法保存标定图：{name}')
            (output / area / f'{name}.png').write_bytes(data.tobytes())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=LOCAL)
    parser.add_argument('--village', nargs=3, type=Path, help='上坡、横移、前进三个实拍目录，各含 0.png 和 end.png')
    parser.add_argument('--valley', nargs=5, type=Path, help='依次提供起跳、织梦网、联机邀请、一颗、三颗截图')
    args = parser.parse_args()
    if not (args.village or args.valley):
        parser.error('至少指定一个分区的实拍素材')
    build(args.output, village=args.village, valley=args.valley)
