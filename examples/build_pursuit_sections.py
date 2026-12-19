"""生成可回放的分段补跑演示，所有图片、动作和地标均为合成数据。"""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

CAPS = (14, 16, 10)


def build(root, initial=(14, 15, 10), miss_once=False):
    if len(initial) != 3 or any(not 0 <= v <= c for v, c in zip(initial, CAPS)) or sum(initial) == 40:
        raise ValueError('演示需要蒂多尼村三个未全部收齐的路段读数')
    root.mkdir(parents=True, exist_ok=False)
    frames = root / 'frames'
    frames.mkdir()
    boxes = {}
    tiles = {}
    rng = np.random.default_rng(445)
    reference = np.zeros((540, 960, 3), np.uint8)

    def mark(name, x, y, tile):
        h, w = tile.shape[:2]
        boxes[name] = ['reference.png', x, y, w, h]
        tiles[name] = tile
        reference[y:y+h, x:x+w] = tile

    for i, name in enumerate(('hud', 'start', 'end1', 'end2', 'end3', 'finish', 'invite')):
        mark(name, 180+i*90, 260, rng.integers(0, 255, (48, 70, 3), np.uint8))
    for n in range(41):
        board = np.zeros_like(reference)
        for i, cap in enumerate((40, *CAPS)):
            if n > cap:
                continue
            tile = np.zeros((30, 68, 3), np.uint8)
            cv2.putText(tile, f'{n}/{cap}', (2, 22), cv2.FONT_HERSHEY_SIMPLEX, .68,
                        (255, 255, 255), 2, cv2.LINE_AA)
            name = f'part/{i}/{n}' if i else f'count/{n}'
            mark(name, 84, 90+i*35, tile)
            boxes[name][0] = f'number-{n}.png'
            board[90+i*35:120+i*35, 84:152] = tile
        (root / f'number-{n}.png').write_bytes(cv2.imencode('.png', board)[1].tobytes())
    (root / 'reference.png').write_bytes(cv2.imencode('.png', reference)[1].tobytes())

    parts = list(initial)
    index = 0
    def emit(label, repeats=2):
        nonlocal index
        screen = np.zeros_like(reference)
        names = ['hud', label, f'count/{sum(parts)}', *(f'part/{i}/{v}' for i, v in enumerate(parts, 1))]
        for name in names:
            _, x, y, w, h = boxes[name]
            screen[y:y+h,x:x+w] = tiles[name]
        png = cv2.imencode('.png', screen)[1].tobytes()
        for _ in range(repeats):
            (frames / f'{index:04d}.png').write_bytes(png)
            index += 1

    sections = []
    for i, cap in enumerate(CAPS, 1):
        end = f'end{i}'
        sections.append(dict(capacity=cap,
            steps=[dict(action='move', direction='W', before=['start'], after=[end])],
            back=[dict(action='move', direction='S', before=[end], after=['start'])]))
    spec = dict(area='蒂多尼村', hud='hud', start='start', finish='finish', blocked=['invite'],
                sections=sections, max_no_progress=2)
    data = dict(simulation=True, markers=boxes, pursuit=spec)
    (root / 'profile.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')
    emit('start')
    while sum(parts) < 40:
        i = next(k for k, n in enumerate(parts) if n != CAPS[k])
        emit('start')
        if miss_once:
            miss_once = False
        else:
            parts[i] = CAPS[i]
        if sum(parts) == 40:
            emit('finish')
        else:
            emit(f'end{i+1}', 6)  # 抵达、读数、出发返回
            emit('start', 4)       # 返回、读数
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--initial', type=int, nargs=3, default=[14, 15, 10])
    parser.add_argument('--miss-once', action='store_true')
    args = parser.parse_args()
    build(args.folder, args.initial, args.miss_once)
