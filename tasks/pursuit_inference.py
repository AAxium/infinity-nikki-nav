"""攻略录像中的动作线索。时间属于原片，轨迹坐标属于各自独立的小地图段。"""

import math

import cv2
import numpy as np


_Y, _X = np.ogrid[-28:29, -28:29]
_RING = (23**2 <= _X**2 + _Y**2) & (_X**2 + _Y**2 <= 28**2)


def flower_open(frame, x, y):
    # 亮白花瓣在“可用”和“已展开”时都会出现。排除金色可用外圈及被遮挡的情况。
    x, y = x + 13, y + 16
    if x < 28 or y < 28 or y+28 >= frame.shape[0] or x+28 >= frame.shape[1]:
        return False
    ring = frame[y-28:y+29, x-28:x+29][_RING].astype(np.int16)
    blue, green, red = ring.T
    gold = (red > 155) & (red > blue+21) & (green > blue+8)
    return bool(gold.mean() < .10 and (blue-red).mean() > 8)


def background_shift(prev, gray):
    """在 426×240 的两侧地形上估计相机运动，排除角色、任务栏和底部字幕。"""
    mask = np.zeros_like(prev)
    mask[64:180, 80:170] = mask[64:180, 250:340] = 255
    points = cv2.goodFeaturesToTrack(prev, 110, .012, 7, mask=mask)
    if points is None or len(points) < 10:
        return None
    moved, status, error = cv2.calcOpticalFlowPyrLK(
        prev, gray, points, None, winSize=(15, 15), maxLevel=2)
    valid = (status.ravel() > 0) & (error.ravel() < 16)
    src, dst = points[valid].reshape(-1, 2), moved[valid].reshape(-1, 2)
    if len(src) < 10:
        return None
    # 近处岩壁与远景有明显视差时，一个仿射矩阵无法同时拟合两侧。
    # 只在大量跟踪点的垂直方向一致时使用中位数。
    dx, dy = (dst-src).T
    if len(src) >= 30 and (dy > 7).mean() >= .55 and (np.abs(dx) < .8*dy).mean() >= .45:
        return float(np.median(dx)), float(np.median(dy))
    matrix, mask = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=3)
    if matrix is None or mask.sum() < max(10, len(src) * .32):
        return None
    if not .87 < matrix[0, 0] < 1.13 or abs(matrix[0, 1]) > .12:
        return None
    x, y = matrix @ np.array([213, 120, 1]) - [213, 120]
    return float(x), float(y)


def _match(gray, box, template):
    x, y, w, h = box
    scores = cv2.matchTemplate(gray[y:y+h, x:x+w], template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (u, v) = cv2.minMaxLoc(scores)
    return score, x + u, y + v


class ActionReader:
    """按 10 Hz 采样。检测亮起的飞花图标、跳跃图标闪光以及没有按键证据的上升。"""

    def __init__(self, jump, flower=None):
        if jump.std() < 20 or (flower is not None and (flower.std() < 20 or (flower > 210).sum() < 30)):
            raise ValueError('攻略图标模板不可用')
        self.jump = jump
        self.flower = flower
        self.reset()

    def reset(self):
        self.previous = None
        self.position = None
        self.last = None

    def read(self, t, frame):
        if frame.shape[:2] != (480, 852):
            raise ValueError('仅支持已对齐的 852×480 攻略片')
        if self.last is not None and not .05 < t - self.last < .15:
            self.reset()
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (426, 240), interpolation=cv2.INTER_AREA)
        shift = background_shift(self.previous, small) if self.previous is not None else None
        self.previous, self.last = small, t
        # 上升可能来自弹床、织梦网或转镜头，不能自动映射为空格。
        rise = bool(shift and 7 < shift[1] < 42 and abs(shift[0]) < shift[1] * .65)

        lit = False
        if self.flower is not None:
            score, x, y = _match(gray, (15, 412, 98, 52), self.flower)
            patch = gray[y:y+self.flower.shape[0], x:x+self.flower.shape[1]]
            lit = bool(score >= .84 and patch[self.flower > 210].mean() >= 220
                       and flower_open(frame, x, y))

        # 按下时图标会缩放。只比较上一帧已经可靠定位的按钮区域，忽略持续金色背景。
        flash = False
        if self.position:
            x, y = self.position
            h, w = self.jump.shape
            patch = frame[y:y+h, x:x+w].astype(np.int16)
            warm = patch[:, :, 2] - patch[:, :, 0]
            flash = bool((warm > 25).mean() > .38 and warm.mean() > 16)
        score, x, y = _match(gray, (730, 424, 71, 49), self.jump)
        self.position = None
        if score >= .86:
            h, w = self.jump.shape
            patch = frame[y:y+h, x:x+w].astype(np.int16)
            if (patch[:, :, 2] - patch[:, :, 0]).mean() < 10:
                self.position = (x, y)
        return dict(t=t, rise=rise, jump=flash, glide=lit)


def events(samples):
    """只合并时间连续的证据；短暂的按钮闪光和持续状态分别处理。"""
    result = []
    for key, minimum in [('jump', 1), ('rise', 3), ('glide', 3)]:
        run = []
        for sample in [*samples, None]:
            if run and (not sample or not sample[key] or not 0 < sample['t'] - run[-1] < .15):
                if len(run) >= minimum:
                    result.append(dict(kind=key, start=round(run[0], 3), end=round(run[-1], 3),
                                       samples=len(run)))
                run = []
            if sample and sample[key]:
                run.append(sample['t'])
    return sorted(result, key=lambda row: row['start'])


def map_motion(track, hz, keep):
    """由同一轨迹段的保留点给出行进方位与转折；不推断相机角或鼠标量。"""
    points = list(zip(track[1::2], track[2::2]))
    times = [(track[0] + i) / hz for i in keep]
    legs = []
    previous = None
    for i, (a, b) in enumerate(zip(keep, keep[1:])):
        x, y = points[a]
        u, v = points[b]
        distance = math.hypot(u - x, v - y)
        if distance < 2:
            previous = None
            continue
        heading = math.degrees(math.atan2(u - x, y - v)) % 360
        step = dict(start=times[i], end=times[i+1], bearing=round(heading, 1),
                    delta=[round(u - x, 2), round(v - y, 2)])
        if previous is not None:
            change = (heading - previous + 180) % 360 - 180
            if abs(change) >= 35:
                step['turn_degrees'] = round(change, 1)
        legs.append(step)
        previous = heading
    return legs
