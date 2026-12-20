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


def add_ridge(output, facing, collected, reference):
    """只向已有落石谷标定追加两帧。用原片独立校验本机截图的计数。"""
    from tasks.pursuit_replay import CounterReader, counter_patch
    from tools.replay_valley import counter_frames, read_video

    views = TrialViews.load(output)
    if 'three' not in views.refs or 'aligned' in views.refs:
        raise ValueError('请先标定落石谷基础画面，已有灰石标定不能覆盖')
    anchors = counter_frames()
    patches = {i: counter_patch(f) for i, f in read_video(reference, set(anchors.values()))}
    reader = CounterReader({n: patches[i] for n, i in anchors.items()})
    sources = {'aligned': load_reference(facing), 'six': load_reference(collected)}
    for name, count in (('aligned', 3), ('six', 6)):
        frame = sources[name]
        views.check(frame)
        if reader.classify(counter_patch(frame)) != count or views.identify(frame) is not None:
            raise ValueError(f'需要未与原有地标重合的 {count} 颗画面')
    refs = {name: extract(name, frame) for name, frame in sources.items()}
    extended = TrialViews({**views.refs, **refs})
    for name, frame in sources.items():
        if extended.identify(frame) != name:
            raise ValueError(f'灰石实拍地标不唯一：{name}')
    encoded = {}
    for name, frame in refs.items():
        ok, data = cv2.imencode('.png', frame)
        if not ok:
            raise ValueError(f'无法保存标定图：{name}')
        encoded[name] = data.tobytes()
    folder = output / 'valley-ridge'
    folder.mkdir(exist_ok=False)
    for name, content in encoded.items():
        (folder / f'{name}.png').write_bytes(content)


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
    parser.add_argument('--valley', nargs=5, type=Path, help='依次提供起跳、织梦网前的矮石、联机邀请、一颗、三颗截图')
    parser.add_argument('--valley-ridge', nargs=3, type=Path, metavar=('THREE', 'SIX', 'P6'),
                        help='单独追加已对准灰石的三颗截图、六颗截图、落石谷原片')
    args = parser.parse_args()
    if args.valley_ridge:
        if args.village or args.valley:
            parser.error('--valley-ridge 只用于已有标定目录')
        add_ridge(args.output, *args.valley_ridge)
        sys.exit(0)
    if not (args.village or args.valley):
        parser.error('至少指定一个分区的实拍素材')
    build(args.output, village=args.village, valley=args.valley)
