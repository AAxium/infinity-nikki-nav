"""只读录像定位。匹配结果是参考片时间，不是游戏坐标或拾取回执。"""
from dataclasses import dataclass

import cv2
import numpy as np


def signature(frame):
    # Exclude most HUD, captions and the central character.
    h, w = frame.shape[:2]
    crop = frame[h // 4:4 * h // 5, w // 5:9 * w // 10]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    tile = cv2.resize(gray, (24, 12), interpolation=cv2.INTER_AREA).astype(np.float32)
    tile -= cv2.GaussianBlur(tile, (9, 9), 2)
    tile[4:, 8:13] = 0
    norm = np.linalg.norm(tile)
    if norm < 16:
        return np.zeros(tile.size, np.float32)
    return tile.flatten() / norm


@dataclass(frozen=True)
class Match:
    second: float
    score: float
    segment: int | None
    scene: str | None
    target: int | None


# Coordinates on the 852 x 480 reference canvas.
MAP_LAYOUTS = ((73, 64, 48), (110, 127, 110))
Y, X = np.mgrid[-16:16, -16:16] + .5
MASK = (X**2 + Y**2 < 14**2) & (X**2 + Y**2 > 4**2) & (Y > -7) & (abs(X) < 12)


def map_signature(frame, layout):
    x, y, radius = layout
    h, w = frame.shape[:2]
    crop = frame[round((y-radius)*h/480):round((y+radius)*h/480),
                 round((x-radius)*w/852):round((x+radius)*w/852)]
    tile = cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    tile = cv2.GaussianBlur(tile, (5, 5), 1)
    tile -= cv2.GaussianBlur(tile, (13, 13), 4)
    vec = tile[MASK].flatten()
    return vec / max(100, np.linalg.norm(vec))


class ReplayLocator:
    def __init__(self, replay, references, *, minimap=False):
        self.minimap = minimap
        self.locked = False
        self.replay = replay
        times, vectors = zip(*references)
        self.times = np.asarray(times)
        self.vectors = np.stack(vectors)
        self.previous = None
        self.pending = []
        self.evidence = []
        self.tick = 0
        self.candidates = 0

    def reset(self):
        self.previous = None
        self.locked = False
        self.pending.clear()
        self.evidence.clear()

    def locate(self, frame):
        if self.minimap:
            scores = np.maximum.reduce([
                np.einsum('ij,j->i', self.vectors, map_signature(frame, layout))
                for layout in MAP_LAYOUTS
            ])
        else:
            scores = np.einsum('ij,j->i', self.vectors, signature(frame))
        return self.match_scores(scores)

    def match_scores(self, scores):
        """Apply the same temporal checks to live or precomputed similarities."""
        self.tick += 1
        index = int(scores.argmax())
        t, score = float(self.times[index]), float(scores[index])
        distant = scores[np.abs(self.times - t) > (3 if self.minimap else 2)]
        threshold = (0.66 if self.locked else 0.75) if self.minimap else 0.66
        if score < threshold or (distant.size and score - distant.max() < 0.07):
            self.previous = None
            self.pending.clear()
            self.locked = False
            return None
        previous, self.previous = self.previous, t
        if previous is None or not (-1.5 if self.minimap else 0) <= t - previous <= 1.5:
            self.locked = False
            self.pending = [(t, score)]
            return None
        if self.minimap and not self.locked:
            # Shared icons and stationary arrow overlays can match unrelated maps.
            self.pending = (self.pending + [(t, score)])[-3:]
            strong = min(q for _, q in self.pending[-2:]) >= .86
            if not strong:
                if len(self.pending) < 3:
                    return None
                a, b, c = (point for point, _ in self.pending)
                if abs(c - a) < .4 or (c - b) * (b - a) <= 0:
                    return None
        self.locked = True
        sample = t * self.replay['hz']
        segment = next((i for i, track in enumerate(self.replay['tracks'], 1)
                        if track[0] <= sample <= track[0] + len(track) // 2 - 1), None)
        group = next((g for g in self.replay['groups'] if t <= g['observed']), None)
        if segment is None or group is None:
            return Match(t, score, segment, None, None)
        if self.minimap:
            self.candidates += 1
            # Require multiple positions on the same uninterrupted map segment.
            self.evidence = [(i, s, u) for i, s, u in self.evidence
                             if self.tick - i <= 20 and s == segment
                             and abs(t - u) <= 1.5 * (self.tick - i)]
            self.evidence.append((self.tick, segment, t))
            if len(self.evidence) < 4 or max(abs(t - u) for _, _, u in self.evidence) < 1:
                return None
        return Match(t, score, segment, group['scene'], group['last'])


def reference_canvas(frame):
    if frame.shape[:2] == (480, 852):
        return frame
    return cv2.resize(frame, (852, 480), interpolation=cv2.INTER_AREA)


def counter_patch(frame):
    return reference_canvas(frame)[75:120, 390:470].copy()


def counter_detail(patch):
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return gray - cv2.GaussianBlur(gray, (9, 9), 2)


class CounterReader:
    """Match repeated HUD readings only. Never infer a position from a count."""

    def __init__(self, templates):
        self.templates = {k: counter_detail(v)[17:31, 29:49]
                          for k, v in templates.items()}
        self.previous = None

    def classify(self, patch):
        """单帧读数只用于校验标定素材。跟跑进度必须通过 read 连续确认。"""
        gray = counter_detail(patch)
        scores = sorted(((float(cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED).max()), k)
                         for k, template in self.templates.items()), reverse=True)
        best, count = scores[0]
        if best < 0.84 or best - scores[1][0] < 0.04:
            return None
        return count

    def read(self, patch):
        count = self.classify(patch)
        previous, self.previous = self.previous, count
        return count if count == previous else None


class Milestones:
    """Require the observed sequence from its start. Never skip a missing group."""

    def __init__(self, groups):
        self.remaining = iter([0] + [group['last'] for group in groups])
        self.expected = next(self.remaining)
        self.confirmed = None

    def update(self, reading):
        if reading is None or reading != self.expected:
            return False
        self.confirmed = reading
        self.expected = next(self.remaining, None)
        return True

def consistent_progress(replay, checkpoint, second):
    """Allow timing slack around pickup animations, never infer a missing count."""
    if checkpoint is None:
        return True
    groups = replay['groups']
    index = next((i for i, group in enumerate(groups) if group['last'] == checkpoint), -1)
    low = groups[index]['near'] if index >= 0 else replay['start']
    high = groups[min(index + 1, len(groups) - 1)]['observed']
    return low - 3 <= second <= high + 1.5


class RouteMotion:
    """Classify ordered 2 Hz observations within a single reference segment."""

    def __init__(self):
        self.history = []
        self.segment = None

    def observe(self, match):
        if match is None or match.target is None:
            self.history.clear()
            self.segment = None
            return 'unknown'
        if match.segment != self.segment:
            self.history.clear()
            self.segment = match.segment
        self.history.append(match.second)
        self.history = self.history[-5:]
        if len(self.history) < 3:
            return 'acquiring'
        recent = self.history[-3:]
        if recent[0] - recent[-1] >= .8 and recent[0] > recent[1] > recent[2]:
            return 'backtracking'
        if max(self.history) - min(self.history) <= .3:
            return 'stationary'
        delta = self.history[-1] - self.history[0]
        if delta <= -.8:
            return 'backtracking'
        return 'forward' if delta >= .5 else 'uncertain'
