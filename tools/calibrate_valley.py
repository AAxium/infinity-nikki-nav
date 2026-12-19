"""由落石谷实拍截图生成两个独立短动作配置，绝不连接游戏。"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tasks.visual_flow import compile_steps, Markers, image

# 只取地形、交互提示和任务栏，不依赖人物服饰。
BOXES = {
    'investigate': (0, 520, 211, 46, 19),
    'entryRock': (0, 230, 114, 155, 67),
    'objective': (1, 75, 141, 134, 34),
    'count/0': (1, 478, 104, 34, 14),
    'takeoff': (1, 353, 101, 89, 60),
    'net': (2, 376, 46, 179, 78),
    'invite': (3, 327, 253, 66, 18),
    'count/1': (4, 478, 104, 34, 14),
    'twoCrystals': (4, 461, 117, 75, 42),
    'count/3': (5, 478, 104, 34, 14),
    'segment3': (5, 84, 180, 54, 13),
}


def build(paths, output):
    if len(paths) != 6 or len(set(paths)) != 6:
        raise ValueError('需要六个不同的实拍画面')
    markers = {name: [str(paths[i].resolve()), x, y, w, h]
               for name, (i, x, y, w, h) in BOXES.items()}
    routes = {
        'entry': [
            dict(action='key', key='F', before=['entryRock', 'investigate'],
                 after=['objective', 'count/0', 'takeoff']),
            dict(action='jump', direction='W', before=['objective', 'count/0', 'takeoff'],
                 after=['net'], timeout=1.2),
        ],
        'platform': [
            dict(action='move', direction='W', before=['twoCrystals', 'count/1'],
                 after=['count/3', 'segment3'], timeout=1.2),
        ],
    }
    reader = Markers(output, markers)
    frames = [image(path) for path in paths]
    for name, (index, *_) in BOXES.items():
        if not reader.matches(frames[index], name):
            raise ValueError(f'标定图未匹配 {name}')
    for name, expected in [('entry', [0, 1, 2]), ('platform', [4, 5])]:
        steps = routes[name]
        for step in steps:
            step['blocked'] = ['invite']
        compile_steps(steps, reader, {})
        for i, names in enumerate([steps[0]['before'], *[s['after'] for s in steps]]):
            matches = [j for j, frame in enumerate(frames)
                       if all(reader.matches(frame, key) for key in names)]
            if matches != [expected[i]] or reader.matches(frames[expected[i]], 'invite'):
                raise ValueError(f'画面状态无法区分 {names}')
    output.mkdir(parents=True, exist_ok=False)
    for name, steps in routes.items():
        file = output / (name + '.json')
        file.write_text(json.dumps(dict(markers=markers, route=steps),
                                   ensure_ascii=False, indent=2), encoding='utf8')



if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('frames', nargs=6, type=Path,
                        help='依次提供调查前、零颗起跳点、织梦网、联机邀请、一颗、三颗')
    args = parser.parse_args()
    build(args.frames, args.output)
