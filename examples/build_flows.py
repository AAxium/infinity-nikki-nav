"""生成三段可供回放的合成界面序列。不会截屏或向游戏输入。"""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def make(root, daily=False, *, pursuit=False):
    root.mkdir(parents=True, exist_ok=False)
    frames = root / 'frames'
    frames.mkdir()
    markers = {}
    board = np.zeros((540, 960, 3), np.uint8)
    board[:] = (58, 28, 46)
    config = {'simulation': True, 'markers': markers}
    sequence = []

    def panel(name, text, slot):
        x, y = 30 + 450 * (slot // 8), 30 + 60 * (slot % 8)
        board[y : y + 48, x : x + 410] = (140, 60, 205)
        cv2.putText(board, text, (x + 8, y + 33), cv2.FONT_HERSHEY_SIMPLEX, 0.74, (255, 255, 255), 2)
        markers[name] = ['reference.png', x, y, 410, 48]

    def step(action, before, after, **kw):
        sequence.extend([before, after])
        return {'action': action, 'before': before, 'after': after, **kw}

    if pursuit:
        for i, name in enumerate(
            ('Card', 'Page1', 'Page2', 'Page3', 'Page4', 'Claw', 'Slot2', 'Equipped', 'Start', 'Finish')
        ):
            panel(name, name, i)
        config['pursuit'] = {
            'cards': {'Card': '蜗牛农场'},
            'pages': ['Page1', 'Page2', 'Page3', 'Page4'],
            'slots': ['Claw', 'Slot2'],
            'icons': {'黏黏爪': 'Claw'},
            'equipped': {'黏黏爪': 'Equipped'},
            'open': {'key': 'TAB'},
            'hold': True,
            'next': {'key': 'E'},
            'steps': {
                '蜗牛农场': [{'action': 'move', 'direction': 'W', 'before': ['Start'], 'after': ['Finish']}]
            },
        }
        sequence.extend(
            [
                ['Card'],
                ['Card'],
                ['Page2'],
                ['Page3'],
                ['Page4'],
                ['Page1', 'Claw'],
                ['Equipped'],
                ['Start'],
                ['Finish'],
            ]
        )
    elif not daily:
        labels = ['Start', 'Ledge', 'Airborne', 'Gliding', 'Landed', 'Small']
        for slot, name in enumerate(labels):
            panel(name, name, slot)
        config['bindings'] = {'漂浮': 'SPACE', '变小': '3'}
        config['route'] = [
            step('move', ['Start'], ['Ledge'], direction='W'),
            step('jump', ['Ledge'], ['Airborne'], direction='W'),
            step('glide', ['Airborne'], ['Gliding'], ability='漂浮', direction='W'),
            step('wait', ['Gliding'], ['Landed']),
            step('ability', ['Landed'], ['Small'], ability='变小'),
        ]
    else:
        data = json.loads(Path(__file__).with_name('daily_wishes.json').read_text(encoding='utf8'))
        rows = []
        for i, entry in enumerate(data['wishes']):
            panel(str(i), f'Wish {i + 1}  {entry["kind"]}  +{entry["points"]}', i)
            rows.append({str(i): entry})
        panel('score', 'Score 100', 6)
        panel('balance/87', 'Energy 87', 7)
        config['daily'] = {
            'score': {'score': 100},
            'energy': {'balance/87': 87},
            'rows': rows,
            'exchange_seconds': 30,
        }
        sequence.append(list(markers))
        for i, (key, text) in enumerate(
            [
                ('item/完成一次幻境挑战', 'Sweep'),
                ('item/闪亮泡泡', 'Bubbles'),
                ('count/1', 'Quantity 1'),
                ('count/4', 'Quantity 4'),
                ('cost/40', 'Cost 40'),
                ('balance/47', 'Energy 47'),
                ('balance/7', 'Energy 7'),
                ('confirm', 'Confirm'),
            ],
            8,
        ):
            panel(key, text, i)
        # 部分标记取自第二张参考画面。
        cv2.imencode('.png', board)[1].tofile(str(root / 'reference.png'))
        board[:] = (58, 28, 46)
        for i, key in enumerate(['swept', 'camera', 'photo', 'exchanged', 'full_reward']):
            panel(key, key, 8 + i)
            markers[key][0] = 'result.png'
        config['recipes'] = {
            'sweep/完成一次幻境挑战': [
                step(
                    'click',
                    ['confirm', 'item/完成一次幻境挑战', 'count/1', 'cost/40', 'balance/87'],
                    ['swept', 'balance/47'],
                    target='confirm',
                )
            ],
            'task/拍照': [step('key', ['camera'], ['photo'], key='F')],
            'bubbles/闪亮泡泡': [
                step(
                    'click',
                    ['confirm', 'item/闪亮泡泡', 'count/4', 'cost/40', 'balance/47'],
                    ['exchanged', 'balance/7', 'full_reward'],
                    target='confirm',
                )
            ],
        }
        # 配置只给出按钮与结果，余额、数量等由执行器追加。
        for key, recipe in config['recipes'].items():
            if key.startswith(('sweep/', 'bubbles/')):
                for field in ('before', 'after'):
                    recipe[0][field] = recipe[0][field][:1]
    cv2.imencode('.png', board)[1].tofile(str(root / ('result.png' if daily else 'reference.png')))
    (root / 'profile.json').write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf8')
    sources = {
        p.name: cv2.imdecode(np.fromfile(str(p), np.uint8), cv2.IMREAD_COLOR) for p in root.glob('*.png')
    }
    for index, visible in enumerate(sequence):
        screen = np.zeros_like(board)
        screen[:] = (58, 28, 46)
        for name in visible:
            filename, x, y, w, h = markers[name]
            screen[y : y + h, x : x + w] = sources[filename][y : y + h, x : x + w]
        for j in range(2):
            cv2.imencode('.png', screen)[1].tofile(str(frames / f'{2 * index + j:03d}.png'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    make(args.directory / 'route')
    make(args.directory / 'daily', daily=True)
    make(args.directory / 'pursuit', pursuit=True)
