"""落石谷高台。用小地图视野扇形测量镜头，用道路和锚点测量相对位移。"""
from dataclasses import dataclass
from functools import lru_cache
import math

import cv2
import numpy as np

from core.vision.heading import angular_diff_deg


# 实拍归一化截图和 P6 原片的 HUD 布局不同。屏幕坐标，向右 0°，向下 90°。
CLIENT = (89, 60, 1.)
GUIDE = (73, 64, 852 / 960)


@lru_cache(maxsize=2)
def _polar_grid(layout):
    x, y, scale = layout
    r = np.arange(11, 24) * scale
    theta = np.deg2rad(np.arange(360))[:, None]
    return ((x + r * np.cos(theta)).astype(np.float32),
            (y + r * np.sin(theta)).astype(np.float32))


def view_angle(frame, layout=CLIENT):
    """在落石谷黄色地形上找两条相隔 90° 的视野边。角色箭头不随原地转镜头旋转。"""
    x, y = _polar_grid(layout)
    # 扇形令地面偏白，蓝通道的亮度差最明显。裁掉河道、图标和文字的极值。
    ring = cv2.remap(frame[:100, :130, 0], x, y, cv2.INTER_LINEAR)
    ring = np.clip(ring, 75, 130).astype(np.float32)
    change = np.mean([np.roll(ring, -k, axis=0) - np.roll(ring, k, axis=0)
                      for k in range(3, 8)], axis=0)
    edge = np.median(np.clip(change, -42, 42), axis=1)
    left, right = np.roll(edge, 45), -np.roll(edge, -45)
    profile = np.median(ring, axis=1)
    inside = cv2.blur(np.tile(profile, 3)[None, :], (71, 1))[0, 360:720]
    score = .25 * np.minimum(left, right) + .375 * (left + right) - 1.2 * np.maximum(115 - inside, 0)
    best = int(score.argmax())
    other = score[np.abs((np.arange(360) - best + 180) % 360 - 180) > 12]
    if min(left[best], right[best]) < 12 or score[best] < 18 or score[best] - other.max() < 7:
        return None
    return (best + 180) % 360 - 180


def ridge_offset(frame, reference):
    """两块固定地形须给出相同位移。避开中央箭头、扇形与小地图下方的遮挡。"""
    shifts = []
    margin = 6
    for x, y, w, h in ((65, 31, 45, 16), (92, 39, 28, 20)):
        patch = reference[y:y+h, x:x+w]
        area = frame[y-margin:y+h+margin, x-margin:x+w+margin]
        if patch.std(axis=(0, 1)).max() < 10:
            return None
        scores = cv2.matchTemplate(area, patch, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (u, v) = cv2.minMaxLoc(scores)
        scores[max(0, v-1):v+2, max(0, u-1):u+2] = -1
        if peak < .88 or peak - scores.max() < .04:
            return None
        shifts.append((u - margin, v - margin))
    return shifts[0] if math.dist(*shifts) <= 1 else None


@dataclass(frozen=True)
class RidgePose:
    angle: int
    offset: tuple[int, int]
    aligned: bool


class RidgeControl:
    """只在高台三颗处运行。每个转向脉冲都需要新的、稳定的画面回执。"""

    def __init__(self, start, goal):
        self.goal = goal
        self.target = view_angle(goal)
        initial = view_angle(start)
        if (initial is None or self.target is None or not 35 <= self.target <= 100
                or not 12 <= angular_diff_deg(initial, self.target) <= 120):
            raise ValueError('落石谷标定图无法确认高台左转角度')
        self.initial = self.read(start, False)
        self.check_path(self.initial)

    def read(self, frame, aligned):
        angle = view_angle(frame)
        shift = ridge_offset(frame, self.goal)
        if angle is None or shift is None:
            raise ValueError('看不清视野扇形或高台小地图地标')
        return RidgePose(angle, shift, aligned)

    def check_path(self, pose):
        # 小地图北向固定，目标相对于当前位置的方向与地形偏移同向。
        x, y = pose.offset
        angle = math.radians(self.target)
        along = x * math.cos(angle) + y * math.sin(angle)
        cross = y * math.cos(angle) - x * math.sin(angle)
        if abs(cross) > 1.5 or along < -1 or along > 5.5:
            raise ValueError('已偏离高台接近路线')
        return along

    def align(self, device, observe, log):
        device.release()
        deadline = device.now() + 6

        def sample():
            device.pause()
            pose = observe()
            if device.now() >= deadline:
                raise TimeoutError('高台对准超时')
            return pose

        def settled(previous=None, dx=0):
            # 给游戏留出输入延迟，只在方向响应且连续两帧稳定后才允许下一步。
            started = device.now()
            last = None
            while device.now() - started < .65:
                pose = sample()
                if math.dist(pose.offset, self.initial.offset) > 1.5:
                    raise ValueError('转向期间位置变化')
                if previous:
                    change = angular_diff_deg(pose.angle, previous.angle)
                    if abs(change) > 32 or (abs(change) >= 2 and change * dx < 0):
                        raise ValueError('镜头转向异常')
                    if abs(change) < 2 or device.now() - started < .08:
                        last = None
                        continue
                if last and abs(angular_diff_deg(pose.angle, last.angle)) <= 1:
                    return pose
                last = pose
            raise TimeoutError('转向无回执或视角未稳定')

        pose = settled()
        if abs(angular_diff_deg(pose.angle, self.initial.angle)) > 8:
            raise ValueError('高台起始视角不符')
        gain, previous_dx, reversals = None, 0, 0
        for _ in range(16):
            error = angular_diff_deg(self.target, pose.angle)
            if abs(error) <= 4:
                break
            size = 32 if gain is None else max(4, min(72, round(.8 * abs(error) / gain)))
            dx = size if error > 0 else -size
            if dx * previous_dx < 0:
                reversals += 1
                if reversals > 1:
                    raise ValueError('镜头转向反复越过目标')
            log(f'高台视角 {pose.angle}° → {self.target}°，水平转向 {dx}')
            device.send({'action': 'turn', 'dx': dx})
            updated = settled(pose, dx)
            gain = abs(angular_diff_deg(updated.angle, pose.angle) / dx)
            previous_dx, pose = dx, updated
        if abs(angular_diff_deg(self.target, pose.angle)) > 4:
            raise TimeoutError('高台转向未收敛')

        def approach_distance(p):
            if abs(angular_diff_deg(self.target, p.angle)) > 5:
                raise ValueError('接近灰石时镜头偏离')
            return self.check_path(p)

        distance = approach_distance(pose)
        if distance > 1:
            log(f'高台沿目标方向接近，剩余 {distance:.1f} 小地图像素')
            improved = started = device.now()
            try:
                device.send({'action': 'move', 'direction': 'W'})
                while device.now() - started < .7:
                    pose = sample()
                    remaining = approach_distance(pose)
                    if remaining <= 1 or pose.aligned:
                        break
                    if remaining > distance + .5 or device.now() - improved > .32:
                        raise ValueError('未接近灰石，停止前进')
                    if remaining < distance - .25:
                        improved, distance = device.now(), remaining
                else:
                    raise TimeoutError('接近灰石超时')
            finally:
                device.release()

        hits = 0
        started = device.now()
        while device.now() - started < .8:
            pose = sample()
            distance = approach_distance(pose)
            hits = hits + 1 if pose.aligned and abs(distance) <= 1 else 0
            if hits == 2:
                log('已确认灰石、紫球与三颗计数')
                return
        raise TimeoutError('未确认灰石和紫球，取消起跳')
