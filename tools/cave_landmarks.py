"""P3 全片只读地标复测。用一组画面制作模板，另外两组按完整时间顺序盲扫。"""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tasks.pursuit_cave import COUNTS, REPLAY, CaveGuide, CaveProgress, anchors, panel_patch
from tasks.pursuit_cave_landmarks import (
    LANDMARKS, TEMPLATES, CaveLandmarks, LandmarkTracker, features, reference_frames,
)
from tasks.pursuit_replay import counter_patch
from tools.record_pursuit import write_json
from tools.replay_cave import check_source


def _frames(video, select):
    cap = cv2.VideoCapture(str(video))
    try:
        check_source(cap, video)
        for i in range(int(cap.get(cv2.CAP_PROP_FRAME_COUNT))):
            if not cap.grab():
                raise ValueError(f'录像提前结束于第 {i} 帧')
            if not select(i):
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError(f'缺少第 {i} 帧')
            yield i, frame
    finally:
        cap.release()


def _build(video):
    ids = reference_frames()
    points, hud = set(ids.ravel()), set(anchors())
    if points & hud or len(points) != ids.size or any(i % 3 for i in points | hud):
        raise ValueError('地标、计数和复测样本必须各自独立')
    for row, mark in zip(ids, LANDMARKS):
        if not any(t[0]*6 <= row[0] and row[-1] <= (t[0]+len(t)//2-1)*6 for t in REPLAY['tracks']):
            raise ValueError(f'{mark.name} 参考帧跨越轨迹缺口')
    pictures, counts = {}, {}
    for i, frame in _frames(video, (points | hud).__contains__):
        if i in points:
            pictures[i] = features(frame)
        else:
            counts[i] = counter_patch(frame), panel_patch(frame)
    scenes, maps = zip(*(pictures[i] for i in ids.ravel()))
    counters, panels = zip(*(counts[i] for i in anchors()))
    data = dict(frames=ids, counts=[m.count for m in LANDMARKS],
                scenes=np.stack(scenes), maps=np.stack(maps))
    return data, (np.stack(counters), np.stack(panels))


def check_pairs(hits):
    """对所有视觉候选做双向检查，不受已提示、总数进度或原片时间窗口遮蔽。"""
    pairs = reverse = 0
    for i, a in hits.items():
        for delta in range(1, 9):
            b = hits.get(i + delta)
            if b is None or a.index != b.index:
                continue
            mark = LANDMARKS[a.index]
            for backwards, (first, second) in enumerate(((a, b), (b, a))):
                tracker = LandmarkTracker()
                tracker.observe(first, mark.count, 0.)
                match = tracker.observe(second, mark.count, .1)
                if backwards:
                    reverse += 1
                    if match:
                        raise ValueError(f'{mark.name} 倒序误报，帧 {i+delta} 与 {i}')
                elif match:
                    pairs += 1
                    if max(abs(i - mark.frame), abs(i + delta - mark.frame)) > 15:
                        raise ValueError(f'{mark.name} 窗外重复，帧 {i} 与 {i+delta}')
    return dict(candidates=len(hits), forward_pairs=pairs, reversed_pairs_tested=reverse)


def check_stream(row):
    if [n for n, i in row['counts']] != list(COUNTS):
        raise ValueError(f"{row['size']} 相位 {row['phase']} 计数顺序不全")
    got = [j for j, i in row['landmarks']]
    if got != list(range(len(LANDMARKS))):
        missing = [m.name for j, m in enumerate(LANDMARKS) if j not in got]
        raise ValueError(f"{row['size']} 相位 {row['phase']} 地标顺序异常或缺少 {missing}")
    for j, i in row['landmarks']:
        mark = LANDMARKS[j]
        at = next((n for n, t in reversed(row['counts']) if t <= i), None)
        if at != mark.count or abs(i - mark.frame) > 15 or i % 3 != row['phase']:
            raise ValueError(f'{mark.name} 报告的时间、相位或计数错误')


def run(video, output=None):
    data, counter_refs = _build(video)
    locator = CaveLandmarks(data['scenes'], data['maps'])
    sizes = ('852x480', '960x540')
    visuals = {size: {} for size in sizes}
    streams, guides = {}, {}
    for size in sizes:
        for phase in (1, 2):
            streams[size, phase] = dict(size=size, phase=phase, samples=0, counts=[], landmarks=[])
            guides[size, phase] = CaveGuide(CaveProgress(*counter_refs), locator)
    for i, original in _frames(video, lambda i: i % 3):
        for size, frame in zip(sizes, (original, cv2.resize(original, (960, 540)))):
            key = size, i % 3
            guide, row = guides[key], streams[key]
            row['samples'] += 1
            # 改变时钟起点和运行速度。帧号只用于事后判分，不传给跟跑器。
            timestamp = 40_000 + row['samples'] * (.087 if key[1] == 1 else .133)
            hint, mark = guide.read(frame, timestamp)
            if guide.visual is not None:
                visuals[size][i] = guide.visual
            if hint:
                row['counts'].append([guide.progress.milestones.confirmed, i])
            if mark:
                row['landmarks'].append([LANDMARKS.index(mark), i])
    for row in streams.values():
        check_stream(row)
    audit = {size: check_pairs(hits) for size, hits in visuals.items()}
    points = []
    for j, mark in enumerate(LANDMARKS):
        found = [row['landmarks'][j][1] for row in streams.values()]
        if max(found) - min(found) > 3:
            raise ValueError(f'{mark.name} 跨尺寸或相位不同步')
        points.append(dict(name=mark.name, count=mark.count, reference=mark.frame,
                           confirmed=max(found), frames=found, hint=mark.hint))
    if output is not None:
        output.parent.mkdir(exist_ok=True, parents=True)
        with output.open('xb') as out:
            np.savez_compressed(out, **data)
    return dict(simulation=True, source=video.name, streams=list(streams.values()), audit=audit, points=points)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--templates', type=Path, nargs='?', const=TEMPLATES)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    try:
        result = run(args.video, args.templates)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            write_json(args.report, result)
        print(json.dumps(dict(points=len(result['points']), audit=result['audit']), ensure_ascii=False))
    except (ValueError, OSError, cv2.error) as exc:
        parser.error(str(exc))
