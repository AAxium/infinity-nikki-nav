"""把本地无黑边 16:9 录像按 20 Hz 转为可标定和回放的规范帧。"""

import argparse
import json
import math
from pathlib import Path

import cv2


def extract(video, directory, start, duration):
    if not 0 <= start or not 0 < duration <= 300 or not math.isfinite(start):
        raise ValueError('请指定有效起点和不超过 300 秒的片段')
    capture = cv2.VideoCapture(str(video))
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not capture.isOpened() or not math.isfinite(fps) or fps < 20:
            raise ValueError('需要至少 20 FPS 的可解码本地视频')
        directory.mkdir(parents=True, exist_ok=False)
        first = round(start * fps)
        if first and not capture.set(cv2.CAP_PROP_POS_FRAMES, first):
            raise ValueError('无法定位视频起点')
        count = 0
        positions = []
        while count < round(duration * 20):
            ok, frame = capture.read()
            if not ok:
                break
            height, width = frame.shape[:2]
            if abs(width / height - 16 / 9) > 0.01:
                raise ValueError('需要无黑边 16:9 画面')
            pos = int(capture.get(cv2.CAP_PROP_POS_FRAMES)) - 1
            if pos < first + round(count * fps / 20):
                continue
            norm = cv2.resize(frame, (960, 540), interpolation=cv2.INTER_AREA)
            cv2.imencode('.png', norm)[1].tofile(str(directory / f'{count:06}.png'))
            positions.append(pos)
            count += 1
        if not count:
            raise ValueError('没有可用帧')
        metadata = {'source': video.name, 'fps': fps, 'frames': positions, 'replay_fps': 20}
        (directory / 'source.json').write_text(json.dumps(metadata, ensure_ascii=False), encoding='utf8')
        return count
    finally:
        capture.release()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--start', type=float, default=0)
    parser.add_argument('--seconds', type=float, default=10)
    args = parser.parse_args()
    print(extract(args.video, args.output, args.start, args.seconds))
