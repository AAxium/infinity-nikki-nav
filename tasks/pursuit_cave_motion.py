"""心愿洞窟 P3 手柄录像 → 离线键盘动作假设。时间单位为原片的 1/10 秒。"""
import math
from functools import lru_cache

import cv2
import numpy as np

from core.vision.heading import angular_diff_deg
from tasks.pursuit_cave import REPLAY
from tasks.pursuit_cave_hud import FIRST, CaveHUD
from tasks.pursuit_inference import background_shift
from tasks.pursuit_replay import map_signature


# 原片小地图中心 (80,55)，与落石谷和实机布局均不同。仅分析北向固定的这一版。
# 不在爬绳、乘船、变小穿洞、自动弹升、炮口转场和已在空中的时段拟合步行。
SPECIAL = (
    (480, 770, '变小与两根垂绳'),
    (1110, 1352, '小船与荷叶'),
    (1352, 1370, '荷叶上岸'),
    (1430, 1660, '变小进洞和折返'),
    (1848, 1890, '岩缝漂浮，187.7 秒时已经在空中'),
    (1930, 1950, '小水潭漂浮'),
    (1970, 2100, '第三根垂绳'),
    (2170, 2364, '粉云与大炮'),
    (2445, 2465, '浅水区荷叶'),
    (2488, 2510, '岩岸登高'),
)
# 仅在已抽查地形的起跳前沿重新核验光流和计数。上升单独不能证明按键。
TAKEOFFS = {1352: (17, '荷叶上岸'), 1848: (21, '跨岩缝'),
            1930: (24, '小水潭'), 2488: (37, '浅水岩岸')}

# 仅在核过地面、形态和计数的局部区间重新估计前进，单位 0.1 秒。
# 这些区间仍排除在通用步行推断之外，尤其不能把绳上的运动当成平跑。
PASSAGES = (
    (480, 530, 6, 'restore'),     # 从树洞出来到第一根绳前
    (1430, 1560, 17, 'shrink'),   # 变小穿过两处矮洞进花丛
    (1620, 1660, 21, 'shrink'),   # 从花丛原路穿出
    (2060, 2100, 27, 'restore'),  # 第三根绳后经过锚点
)


def continuous(start, end):
    return any(track[0] * 2 <= start < end <= (track[0] + len(track)//2 - 1) * 2
               for track in REPLAY['tracks'])


@lru_cache(maxsize=1)
def _polar():
    angle = np.radians(np.arange(360))[:, None]
    r = np.arange(11, 27)
    return tuple((55 + d * r).astype(np.float32) for d in (np.cos(angle), np.sin(angle)))


def yaw(tile):
    """用视野扇形相隔 90° 的两边求镜头朝向，向右为 0°，顺时针为正。"""
    x, y = _polar()
    ring = cv2.remap(tile[:, :, 0], x, y, cv2.INTER_LINEAR).astype(np.float32)
    smoothed = cv2.blur(np.tile(ring, (3, 1)), (1, 7))
    edge = np.median(smoothed[366:726] - smoothed[354:714], axis=1)
    left, right = np.roll(edge, 45), -np.roll(edge, -45)
    score = .65 * np.minimum(left, right) + .35 * np.maximum(left, right)
    best = int(score.argmax())
    other = np.abs((np.arange(360) - best + 180) % 360 - 180) > 14
    if min(left[best], right[best]) < 11 or score[best] < 16 or score[best] - score[other].max() < 6:
        return None
    return (best + 180) % 360 - 180


# 避开角色箭头、圆形边框和顶部水印。
_Y, _X = np.mgrid[-55:55, -55:55]
_MASK = ((_X**2 + _Y**2 > 12**2) & (_X**2 + _Y**2 < 37**2) & (_Y > -14)).astype(np.uint8)


def flow(a, b):
    """跟踪小地图上分散的地形角点，检查正反跟踪误差，取地形位移的反向。"""
    a, b = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) for im in (a, b)]
    p = cv2.goodFeaturesToTrack(a, 60, .015, 4, mask=_MASK, blockSize=5)
    if p is None or len(p) < 3:
        return None
    q, ok, err = cv2.calcOpticalFlowPyrLK(a, b, p, None, winSize=(13, 13), maxLevel=1)
    back, ok2, _ = cv2.calcOpticalFlowPyrLK(b, a, q, None, winSize=(13, 13), maxLevel=1)
    valid = ((ok & ok2).ravel() > 0) & (err.ravel() < 13) & (np.linalg.norm((back-p)[:, 0], axis=1) < .8)
    if valid.sum() < 3:
        return None
    delta = (p-q)[valid, 0]
    offset = np.median(delta, axis=0)
    good = np.linalg.norm(delta-offset, axis=1) < 1.2
    if good.sum() < max(3, len(delta)*.6) or np.linalg.norm(np.ptp(p[valid, 0][good], axis=0)) < 10:
        return None
    dx, dy = np.median(delta[good], axis=0)
    return math.hypot(dx, dy), math.degrees(math.atan2(dy, dx))


def direction(angles, motions):
    """两个重叠窗口方向一致，才把摇杆移动近似为单个方向键。"""
    valid = [a for a in angles if a is not None]
    if len(valid) < 4 or len(valid) * 2 < len(angles) or len(motions) < 2:
        return None
    if any(abs(angular_diff_deg(a, valid[0])) > 15 for a in valid):
        return None
    heading = valid[0] + np.median([angular_diff_deg(a, valid[0]) for a in valid])
    keys = []
    for motion in motions:
        if not motion or not 1.5 <= motion[0] <= 8:
            return None
        delta = angular_diff_deg(motion[1], heading)
        axis = round(delta / 90)
        if abs(delta - axis * 90) > 28:
            return None
        keys.append('WDSA'[axis % 4])
    return keys[0] if len(set(keys)) == 1 else None


def turn(angles):
    """记录连续、单向的视角变化。原片测得的角度不能直接用作鼠标 dx。"""
    good = [(i, a) for i, a in enumerate(angles) if a is not None]
    if len(good) < .7*len(angles) or good[0][0] > 1 or good[-1][0] < len(angles)-2:
        return None
    steps = []
    for (i, a), (j, b) in zip(good, good[1:]):
        delta = angular_diff_deg(b, a)
        if j-i > 3 or abs(delta) > 28 * (j-i):
            return None
        steps.append(delta)
    total = sum(steps)
    if 25 <= abs(total) <= 140 and sum(map(abs, steps)) - abs(total) <= 14:
        return total
    return None


def landscape(frame):
    gray = cv2.cvtColor(frame[80:380, 126:726], cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (120, 60), interpolation=cv2.INTER_AREA)


def match_scene(view, reference, *, aligned=False):
    # 起跳时相邻帧地形也会移动。每块最多平移原片 30 px，避开中央角色和底部字幕。
    scores, offsets = [], []
    for x in (6, 30, 72, 96):
        for y in (8, 34):
            patch = reference[y:y+18, x:x+18]
            if patch.std() < 2.5:
                continue
            search = view[y-6:y+24, x-6:x+24]
            _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED))
            scores.append(score)
            if score >= .78:
                offsets.append((u-6)**2 + (v-6)**2)
    if len(scores) < 4 or np.median(scores) < .82:
        return False
    # 同一段绳和近似岩壁可能提前匹配。另核对地形相对目标位置的偏差。
    return not aligned or (len(offsets) >= 3 and np.median(offsets) <= 3)


class CaveMotion:
    """每三帧用中间帧推断动作，其他两帧只供独立时间采样的画面核验。"""

    def __init__(self):
        self.hud = CaveHUD()
        self.samples = {}
        self.maps = {}
        self.angles = {}
        self.rises = set()
        self.previous = None

    def read(self, index, frame):
        self.hud.read(index, frame)
        self.samples[index] = landscape(frame), map_signature(frame, (80, 55, 45))
        if index % 3:
            return
        tick = index // 3
        tile = self.maps[tick] = frame[:110, 25:135].copy()
        self.angles[tick] = yaw(tile)
        if not any(start <= tick <= start + 6 for start in TAKEOFFS):
            return
        small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (426, 240), interpolation=cv2.INTER_AREA)
        if self.previous and self.previous[0] == tick-1:
            shift = background_shift(self.previous[1], small)
            if shift and 7 < shift[1] < 42 and abs(shift[0]) < shift[1] * .65:
                self.rises.add(tick)
        self.previous = tick, small

    def movement(self, start, end):
        angles = [self.angles[t] for t in range(start, end+1)]
        motions = [flow(self.maps[a], self.maps[b]) for a, b in [(start, end), (start+1, end-1)]]
        return direction(angles, motions)

    def passages(self, readings, changes):
        """每窗须在本段形态切换确认后开始。保留原窗口，不合并或跨越变身。"""
        forms = [e for e in changes if e['action'] in ('restore', 'shrink')]
        counts = {a['count']: (a['frame'], b['frame']) for a, b in zip(readings, readings[1:])}
        states = self.hud.states
        moves = []
        for left, right, count, change in PASSAGES:
            if count not in counts:
                continue
            since, until = counts[count]
            state = 'small' if change == 'shrink' else 'normal'
            start = left
            while start + 6 <= right:
                end = start + 6
                first, last = start * 3, end * 3
                latest = next((e for e in reversed(forms) if e['before'] <= last), None)
                region = slice(first-FIRST, last-FIRST+1)
                if (latest and latest['action'] == change and latest['before'] >= left*3
                        and latest['confirmed'] < first and since <= first and last < until
                        and continuous(start, end) and last-FIRST < len(states[state])
                        and states[state][region].all() and not states['air_icon'][region].any()
                        and self.movement(start, end) == 'W'):
                    moves.append((start, end, 'passage', 'W'))
                    start = end
                else:
                    start += 1
        return moves

    def infer(self, readings):
        moves, turns, pending = [], [], []
        start = math.ceil(readings[0]['frame'] / 3)
        last = round(REPLAY['groups'][-1]['observed'] * 10)
        if any(t not in self.maps for t in range(start, last + 1)):
            raise ValueError('心愿洞窟动作采样不完整')
        while start + 6 <= last:
            end = start + 6
            if start in TAKEOFFS:
                count, scene = TAKEOFFS[start]
                seen = next((r['count'] for r in reversed(readings) if r['frame'] <= start*3), None)
                rising = any({t, t+1, t+2} <= self.rises for t in range(start+1, end-1))
                key = self.movement(start, end)
                if seen == count and rising and key == 'W' and continuous(start, end):
                    moves.append((start, end, 'jump', key))
                else:
                    pending.append(dict(second=start/10, scene=scene, count=seen, rise=rising, direction=key))
                start = end
                continue
            if not continuous(start, end) or any(start < b and end > a for a, b, _ in SPECIAL):
                start += 1
                continue
            angle = turn([self.angles[t] for t in range(start, end+1)])
            if angle is not None:
                turns.append(dict(start=start/10, end=end/10, degrees=angle))
                start = end
                continue
            key = self.movement(start, end)
            if key:
                if moves and moves[-1][1:] == (start, 'move', key) and end-moves[-1][0] <= 18:
                    moves[-1] = (moves[-1][0], end, 'move', key)
                else:
                    moves.append((start, end, 'move', key))
                start = end
            else:
                start += 1
        return moves, turns, pending
