"""Build synthetic, replay-only counter fixtures. No movement geometry is inferred."""
import json
from pathlib import Path

import cv2
import numpy as np

from examples.build_flows import make
from tasks.pursuit import KNOWLEDGE


def build(root: Path, area: str):
    route = KNOWLEDGE['routes'][area]
    make(root, pursuit=True)
    path = root / 'profile.json'
    config = json.loads(path.read_text(encoding='utf8'))
    spec = config['pursuit']
    spec['cards'] = {'Card': area}
    checks = spec['checks']['蜗牛农场']
    spec['checks'] = {area: checks}
    checks.update({node: 'Loaded' for node in route['nodes']})
    if route['abilities']:
        first = route['abilities'][0]
        spec['icons'] = {first: 'Claw'}
        spec['equipped'] = {first: 'Equipped'}
    counts = [g['last'] for g in route['replay']['groups']]
    if counts[-1] != 40:
        counts.append(40)
    # Each move is an artificial transition for exercising the controller only.
    spec['steps'] = {area: [dict(action='move', direction='W', before=['Start'],
                                  after=['Finish'], checkpoint=k) for k in counts]}
    board = cv2.imdecode(np.fromfile(root / 'reference.png', np.uint8), 1)
    markers = config['markers']
    images = {}
    for value in [0, *counts]:
        screen = np.zeros_like(board)
        cv2.putText(screen, str(value), (420, 310), cv2.FONT_HERSHEY_SIMPLEX,
                    1.3, (250, 250, 250), 3)
        filename = f'count-{value}.png'
        cv2.imencode('.png', screen)[1].tofile(root / filename)
        name = f'count/{value}'
        markers[name] = [filename, 418, 274, 58, 44]
        images[name] = screen

    sequence = [['Card']]
    if route['nodes']:
        sequence.append(['Loaded'])
    if route['abilities']:
        sequence.append(['Card', 'Equipped'])
    sequence.extend([['Region'], ['count/0']])
    receipt_frames = {}
    for k in counts:
        sequence.extend([['Start'], ['Finish']])
        receipt_frames[k] = len(sequence) * 2
        sequence.append([f'count/{k}'])
    sequence.append(['Pickup', 'Complete'])
    for index, visible in enumerate(sequence):
        screen = np.zeros_like(board)
        for name in visible:
            _, x, y, w, h = markers[name]
            region = np.s_[y:y+h, x:x+w]
            screen[region] = images.get(name, board)[region]
        encoded = cv2.imencode('.png', screen)[1]
        for offset in range(2):
            encoded.tofile(root / 'frames' / f'{2*index+offset:03d}.png')
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), 'utf8')
    return receipt_frames
