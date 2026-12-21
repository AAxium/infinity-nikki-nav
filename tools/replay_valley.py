"""用落石谷 P6 的连续原帧离线核对前九颗。只记录假设动作，不连接游戏。"""
import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys

import cv2
import numpy as np

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.vision.heading import angular_diff_deg
from tasks.pursuit import KNOWLEDGE
from tasks.pursuit_camera import GUIDE, view_angle
from tasks.pursuit_replay import CounterReader, MAP_LAYOUTS, counter_patch, map_signature, signature
from tasks.visual_flow import compile_steps, execute
from tools.record_pursuit import write_json


REPLAY = KNOWLEDGE['routes']['落石谷']['replay']
FPS = REPLAY['fps']
FIRST = 225  # 已进入调查。第一跳早于原手册的小地图轨迹。
# 画面地标、总计数、参考帧。用周围的独立帧验收，参考帧本身不作为地标命中。
GATES = {
    '起点': (0, 240),
    '矮平石': (0, 273),
    '织梦网前': (0, 305),
    '高台': (0, 374),
    '三颗': (3, None),
    '左转对准岩台': (3, 413),
    '灰石': (3, 457),
    '六颗': (6, None),
    '沿星光左转': (6, 528),
    '蓝花前': (6, 549),
    '九颗': (9, None),
}
# 等待原片显示下一地标。触网后由织梦网弹升，转向也没有实测鼠标量。
CAMERA_TARGETS = {'左转对准岩台', '沿星光左转'}
LEGS = (
    ('jump', '矮平石', 1.5), ('jump', '织梦网前', 1.5),
    ('wait', '高台', 2.8), ('move', '三颗', 1.0),
    ('wait', '左转对准岩台', 1.4), ('jump', '灰石', 2.0),
    ('move', '六颗', 1.1), ('wait', '沿星光左转', 2.5),
    ('move', '蓝花前', 1.1), ('jump', '九颗', 1.6),
)


def counter_frames():
    anchors = {0: round(REPLAY['start'] * FPS)}
    anchors.update({g['last']: round(g['observed'] * FPS) for g in REPLAY['groups'][:3]})
    anchors.update({s['count']: s['frame'] for s in REPLAY['counter_frames'] if s['count'] < 9})
    if set(anchors) != set(range(10)):
        raise ValueError('缺少前九颗计数参考帧')
    return anchors


def read_video(path, indexes):
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened() or not math.isclose(cap.get(cv2.CAP_PROP_FPS), FPS, abs_tol=.01):
            raise ValueError('需要落石谷原版 30 fps 分 P')
        for i in range(max(indexes)+1):
            if not cap.grab():
                raise ValueError(f'录像提前结束于第 {i} 帧')
            if i in indexes:
                ok, frame = cap.retrieve()
                if not ok or frame is None or frame.shape[:2] != (480, 852):
                    raise ValueError(f'第 {i} 帧缺失或不是 852×480 原片')
                yield i, frame
    finally:
        cap.release()


@dataclass
class Sample:
    index: int
    count: int | None
    scene: np.ndarray
    minimap: np.ndarray


class Evidence:
    regions = GATES

    def __init__(self, refs):
        self.refs = refs

    def matches(self, sample, name):
        count, ref = GATES[name]
        if count != sample.count:
            return False
        if ref is None:
            return True
        scene, minimap = self.refs[ref]
        return (sample.index != ref and sample.scene @ scene >= .70
                and sample.minimap @ minimap >= .79)


class Playback:
    """只消费录像帧并记录动作；没有键鼠后端。时间来自原始帧号。"""

    def __init__(self, samples):
        self.samples = iter(samples)
        self.index = FIRST - 1
        self.readings = []
        self.actions = []

    def now(self):
        return self.index / FPS

    def frame(self):
        sample = next(self.samples, None)
        if sample is None or sample.index != self.index + 1:
            raise ValueError('缺帧或未确认九颗，停止回放')
        self.index = sample.index
        if sample.count is not None:
            old = self.readings[-1]['count'] if self.readings else -1
            if sample.count < old or sample.count > old+1:
                raise ValueError(f'计数倒退或跳过读数 {old} → {sample.count}')
            if sample.count != old:
                self.readings.append(dict(count=sample.count, frame=self.index, second=round(self.now(), 3)))
        return sample

    def send(self, step):
        self.actions.append(dict(frame=self.index, action=step['action'], direction=step['direction'],
                                 target=step['after'][0]))

    def release(self):
        pass

    def pause(self):
        pass


def verify(samples, refs):
    device = Playback(samples)
    markers = Evidence(refs)
    source = '起点'
    steps = []
    for action, target, timeout in LEGS:
        raw = dict(action=action, before=[source], after=[target], timeout=timeout)
        if action != 'wait':
            raw['direction'] = 'W'
        steps.append(raw)
        source = target
    gates = []
    for step in compile_steps(steps, markers, {}):
        execute([step], markers, device, log=lambda _: None)
        target = step['after'][0]
        gates.append(dict(target=target, frame=device.index, second=round(device.now(), 3),
                          action=step['action'], camera_unverified=target in CAMERA_TARGETS))
    return dict(simulation=True, area='落石谷', readings=device.readings, gates=gates,
                proposed_inputs=device.actions)


def measure_turns(gates, angles):
    """复核原片镜头的转向。不能把视频角度直接用作客户端鼠标位移。"""
    turns = []
    for previous, gate in zip(gates, gates[1:]):
        if not gate['camera_unverified']:
            continue
        start, end = previous['frame'], gate['frame']
        valid = [(i, angles[i]) for i in range(start, end+1) if angles[i] is not None]
        if (len(valid) < max(6, .65 * (end-start+1)) or valid[0][0] > start+3
                or valid[-1][0] < end-3):
            raise ValueError(f"{gate['target']} 的视野扇形证据不足")
        changes = [angular_diff_deg(b, a) for (_, a), (_, b) in zip(valid, valid[1:])]
        if not -135 <= sum(changes) <= -30 or sum(d for d in changes if d > 0) > 15:
            raise ValueError(f"{gate['target']} 与原片左转不一致")
        turns.append(dict(target=gate['target'], first_frame=valid[0][0], last_frame=valid[-1][0],
                          samples=len(valid), left_degrees=-sum(changes)))
    return turns


def run(path):
    anchors = counter_frames()
    scenes = {i for _, i in GATES.values() if i is not None}
    frames = dict(read_video(path, scenes.union(anchors.values())))
    reader = CounterReader({n: counter_patch(frames[i]) for n, i in anchors.items()})
    refs = {i: (signature(frames[i]), map_signature(frames[i], MAP_LAYOUTS[0])) for i in scenes}
    source = read_video(path, range(FIRST, anchors[9]+1))
    angles = {}

    def samples():
        for i, f in source:
            angles[i] = view_angle(f, GUIDE)
            yield Sample(i, reader.read(counter_patch(f)), signature(f), map_signature(f, MAP_LAYOUTS[0]))

    try:
        result = verify(samples(), refs)
        result['guide_turns'] = measure_turns(result['gates'], angles)
        return result
    finally:
        source.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    try:
        result = run(args.video)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            write_json(args.report, result)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, TimeoutError, cv2.error) as exc:
        parser.error(str(exc))
