"""心愿洞窟方向片段的只读复核。仅报告已经经过的画面，不创建输入设备。"""
from dataclasses import dataclass
import math

import numpy as np

from tasks.pursuit_cave_landmarks import terrain_vectors
from tasks.pursuit_cave_motion import match_scene


class SceneIndex:
    """全局搜索整条参考轨迹。不利用当前播放时间、待测片段或累计数筛选地形。"""

    def __init__(self, labels, scenes, maps):
        n = len(labels)
        if (not n or any(i % 3 for i in labels) or any(a >= b for a, b in zip(labels, labels[1:]))
                or scenes.shape != (n, 60, 120) or scenes.dtype != np.uint8
                or maps.shape != (n, 1212) or maps.dtype != np.float32 or not np.isfinite(maps).all()):
            raise ValueError('洞窟轨迹索引的参考帧、地形或小地图不完整')
        self.labels = np.asarray(labels, dtype=int)
        self.scenes = scenes
        self.maps = maps
        self.terrain = terrain_vectors(scenes)

    def locate(self, scene, tile):
        # 对小地图近邻都打分，包括刚低于门限的干扰项，避免在相似岩壁上误判。
        maps = np.einsum('ij,j->i', self.maps, tile)
        near = np.flatnonzero(maps >= .90)
        if not near.size:
            return None
        query = terrain_vectors(scene[None])[0]
        terrain = np.einsum('ij,j->i', self.terrain[near], query)
        scores = .7 * terrain + .3 * maps[near]
        best = int(scores.argmax())
        at = near[best]
        label = int(self.labels[at])
        other = scores[np.abs(self.labels[near] - label) > 6]
        if maps[at] < .91 or (other.size and scores[best] - other.max() < .04):
            return None
        # 镜头运动时固定像素对应的岩石会平移，再按分块地形确认一次。
        if terrain[best] < .74 and not match_scene(scene, self.scenes[at]):
            return None
        return label


@dataclass(frozen=True)
class Observation:
    position: int | None
    count: int | None
    form: str | None


@dataclass(frozen=True)
class Span:
    number: int
    first: int
    last: int
    count: int
    form: str

    def __post_init__(self):
        if (self.first % 3 or self.last % 3 or self.last - self.first < 18
                or self.form not in ('normal', 'small') or not 0 <= self.count < 40):
            raise ValueError('方向片段缺少有效区间、计数或形态')


@dataclass(frozen=True)
class Receipt:
    """first/last 是观察序号，调用方在复测结束后才能映射回录像时刻。"""
    number: int
    first: int
    last: int
    reason: str


class Traversal:
    """一个时刻最多跟踪一段。要求双帧正向越过边界，中途逐帧复核，不跨缺口。"""

    def __init__(self, spans):
        self.spans = tuple(spans)
        if (len({s.number for s in self.spans}) != len(self.spans)
                or any(a.last > b.first for a, b in zip(self.spans, self.spans[1:]))):
            raise ValueError('方向片段重叠、乱序或重复')
        self.index = -1
        self.active = self.previous = self.timestamp = None
        self.attempted = set()
        self.still = 0

    def _close(self, reason):
        active, self.active = self.active, None
        if active is not None:
            span, first = active
            return Receipt(span.number, first, self.index, reason)

    def finish(self):
        self.previous = None
        return self._close('incomplete')

    def observe(self, sample, timestamp):
        self.index += 1
        prior, self.previous = self.previous, None
        if not math.isfinite(timestamp) or (self.timestamp is not None and timestamp <= self.timestamp):
            return self._close('clock')
        last, self.timestamp = self.timestamp, timestamp
        if sample.position is None:
            return self._close('scene')
        if sample.count is None:
            return self._close('counter')
        if sample.form not in ('normal', 'small'):
            return self._close('form')
        self.previous = sample
        if prior is None or timestamp - last > .25 + 1e-9:
            self.still = 0
            return self._close('gap')
        if sample.count != prior.count:
            return self._close('counter')
        if sample.form != prior.form:
            return self._close('form')
        delta = sample.position - prior.position
        self.still = 0 if delta else self.still + 1
        # 参考图每 3 帧一张，独立取最近图有一档量化差。5 Hz 录制的正常前进
        # 会跨 6±3 帧，10 Hz 则为 3±3 帧。9 帧上限仍小于 P3 的最短断轨。
        max_step = 9 if timestamp - last >= 1/6 else 6
        if delta < 0 or delta > max_step or self.still > 1:
            return self._close('reverse' if delta < 0 else 'skip' if delta else 'stationary')
        if not delta:
            return None
        completed = None
        if self.active is not None:
            span, first = self.active
            if sample.position < span.last:
                return None
            completed = self._close('ok' if self.index-first >= 2 else 'sparse')
        # 共用一个边界的两段各自要经过起止检查，不能用第一段的完成代替第二段的开始。
        for span in self.spans:
            # 首次看到起点可从起点本身出发。中断或完成后，停在同一张起点图
            # 不能再次起算，必须观察到从起点之前重新越过边界。
            if (prior.position <= span.first <= sample.position
                    and (prior.position < span.first or span.number not in self.attempted)
                    and sample.count == span.count and sample.form == span.form):
                self.active = span, self.index
                self.attempted.add(span.number)
                break
        return completed
