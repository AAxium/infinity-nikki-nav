"""心愿洞窟只读地标。帧号用于制作模板，跟跑只接收画面、计数和单调时钟。"""
from dataclasses import dataclass
import math
from pathlib import Path
from zipfile import BadZipFile

import numpy as np

from tasks.pursuit_cave import REPLAY
from tasks.pursuit_cave_motion import landscape
from tasks.pursuit_replay import map_signature, reference_canvas


TEMPLATES = Path('cache/pursuit-local/cave-landmarks.npz')
OFFSETS = (-6, -3, 0, 3, 6)


@dataclass(frozen=True)
class Landmark:
    frame: int
    count: int
    name: str
    hint: str


# 位置与下一步分开写。描述攻略做法，不通过角色外观判断变小或漂浮状态。
LANDMARKS = tuple(Landmark(m['reference'], m['count'], m['name'], m['hint'])
                  for m in REPLAY['landmarks'])


def reference_frames():
    return np.array([[mark.frame + offset for offset in OFFSETS] for mark in LANDMARKS])


def features(frame):
    image = reference_canvas(frame)
    return landscape(image), map_signature(image, (80, 55, 45))


def terrain_vectors(scenes):
    # 每侧上下两块独立归一化，去掉中央角色、上方计数与底部字幕。纯色块不放大。
    sides = np.concatenate((scenes[:, 7:53, 6:48], scenes[:, 7:53, 72:114]), axis=2)
    blocks = sides.reshape(-1, 2, 23, 2, 42).transpose(0, 1, 3, 2, 4)
    values = blocks.reshape(len(scenes), 4, -1).astype(np.float32)
    values -= values.mean(axis=2, keepdims=True)
    values /= np.maximum(3 * math.sqrt(values.shape[-1]), np.linalg.norm(values, axis=2, keepdims=True))
    return values.reshape(len(scenes), -1) / 2


@dataclass(frozen=True)
class Match:
    index: int
    phase: int


class CaveLandmarks:
    """只返回唯一地标和前后相位，不使用源视频时间或上一位置缩小搜索范围。"""

    def __init__(self, scenes, maps):
        n = len(LANDMARKS) * len(OFFSETS)
        if (scenes.shape != (n, 60, 120) or scenes.dtype != np.uint8
                or maps.shape != (n, 1212) or maps.dtype != np.float32
                or not np.isfinite(maps).all()
                or not np.allclose(np.linalg.norm(maps, axis=1), 1, atol=.001)):
            raise ValueError('心愿洞窟地标模板尺寸或小地图特征错误')
        self.vectors = terrain_vectors(scenes)
        if np.any(np.linalg.norm(self.vectors, axis=1) < .74):
            raise ValueError('心愿洞窟地标模板地形不清晰')
        self.maps = maps

    @classmethod
    def load(cls, path=TEMPLATES):
        try:
            with np.load(path, allow_pickle=False) as data:
                if (not np.array_equal(data['frames'], reference_frames())
                        or not np.array_equal(data['counts'], [m.count for m in LANDMARKS])):
                    raise ValueError('洞窟地标已更新，请重新生成本地模板')
                return cls(data['scenes'], data['maps'])
        except (BadZipFile, EOFError, KeyError, TypeError) as exc:
            raise ValueError('洞窟地标模板损坏，请重新生成') from exc

    def locate(self, frame):
        return self.match(*features(frame))

    def match(self, scene, tile):
        maps = np.einsum('ij,j->i', self.maps, tile)
        near = np.flatnonzero(maps >= .91)
        if not near.size:
            return None
        vector = terrain_vectors(scene[None])[0]
        scores = np.einsum('ij,j->i', self.vectors[near], vector)
        valid = scores >= .74
        ids = near[valid]
        if not ids.size or ids[0] // len(OFFSETS) != ids[-1] // len(OFFSETS):
            return None
        combined = .70 * scores[valid] + .30 * maps[ids]
        best = int(combined.argmax())
        index, phase = divmod(int(ids[best]), len(OFFSETS))
        # 相似的静止岩壁会让前后帧次序翻转。与另一侧相位差距太小时保持沉默。
        side = np.sign(ids % len(OFFSETS) - 2)
        other = combined[side != side[best]]
        if other.size and combined[best] - other.max() < .002:
            return None
        return Match(index, phase)


class LandmarkTracker:
    """同一地标两次按顺序经过中心相位才提示一次。丢帧、回退或计数冲突不补报。"""

    def __init__(self):
        self.pending = None
        self.last_time = None
        self.announced = -1

    def observe(self, match, count, timestamp):
        previous, self.pending = self.pending, None
        last = self.last_time
        if not math.isfinite(timestamp) or (last is not None and timestamp <= last):
            return None
        self.last_time = timestamp
        if match is None or match.index <= self.announced:
            return None
        mark = LANDMARKS[match.index]
        if count != mark.count:
            return None
        self.pending = match
        if (previous is None or previous.index != match.index or timestamp - last > .25 + 1e-9
                or not previous.phase <= 2 <= match.phase or not 1 <= match.phase - previous.phase <= 2):
            return None
        self.announced = match.index
        return mark
