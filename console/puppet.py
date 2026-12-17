"""任务立绘的骨骼与独立前景。造型坐标统一按宽 470 的原画定义。"""

from dataclasses import dataclass
from math import cos, pi, sin

import cv2
import numpy as np
from PIL import Image, ImageDraw

from console.eyelids import blink, blink_stamps, eye_bounds


@dataclass(frozen=True)
class Joint:
    # 独立旋转的前景沿原画的墨线分离，衬片补齐摆动时会露出的遮挡区。
    pivot: tuple
    outline: tuple
    backing: tuple
    degrees: float


PARTS = {
    'wishes': Joint(  # 帽翼
        (140, 302),
        (
            0,
            226,
            42,
            234,
            54,
            251,
            73,
            259,
            95,
            266,
            116,
            274,
            134,
            281,
            144,
            289,
            150,
            306,
            147,
            317,
            131,
            330,
            111,
            337,
            90,
            344,
            75,
            346,
            54,
            341,
            42,
            330,
            0,
            333,
        ),
        (59, 244, 130, 257, 154, 285, 156, 316, 134, 345, 73, 349, 50, 329, 45, 298),
        4.3,
    ),
    'starlight': Joint(  # 手掌绕腕关节，袖口和手腕由前臂带动
        (397, 521),
        (
            330,
            392,
            352,
            360,
            449,
            371,
            451,
            501,
            426,
            508,
            420,
            520,
            398,
            532,
            374,
            531,
            370,
            518,
            339,
            471,
            336,
            417,
            330,
            403,
        ),
        (375, 517, 390, 512, 409, 514, 422, 519, 429, 538, 371, 538),
        5.4,
    ),
    'collect': Joint(  # 贝雷帽双飘带
        (361, 186),
        (
            349,
            181,
            365,
            183,
            383,
            207,
            400,
            236,
            414,
            245,
            434,
            291,
            434,
            323,
            405,
            325,
            395,
            310,
            372,
            319,
            352,
            318,
            359,
            250,
            359,
            218,
        ),
        (355, 228, 405, 240, 423, 299, 392, 322, 344, 328, 337, 239),
        4.6,
    ),
}


def smooth(x):
    t = np.clip(x, 0, 1)
    return t * t * (3 - 2 * t)


def eyelid(t):
    # 闭合比睁开快，偶尔有连续两次短眨眼。
    cycle = t % 12.6
    for start in (1.55, 5.24, 5.62, 9.35):
        dt = cycle - start
        if 0 <= dt < 0.27:
            return min(dt / 0.085, 1, (0.27 - dt) / 0.135)
    return 0.0


class Puppet:
    """在稀疏网格上混合骨骼权重，保留五官刚性和关节处连续的轮廓。"""

    def __init__(self, name, image, size):
        self.name = name
        self.size = size
        self.part = PARTS[name]
        self.body = image.copy()
        self._separate()
        # 预转换整张 body 为 mRGBA 并缓存独立前景与眼部 ROI，避免每帧整图拷贝与色域转换。
        self._body_mrgba = cv2.cvtColor(np.asarray(self.body), cv2.COLOR_RGBA2mRGBA)
        self._scratch_mrgba = self._body_mrgba.copy()
        self._part_bg = self.body.crop(self.box)
        ex1, ey1, ex2, ey2 = eye_bounds(name, self.body.width)
        self._eye_box = (
            max(0, ex1),
            max(0, ey1),
            min(self.body.width, ex2),
            min(self.body.height, ey2),
        )
        bx1, by1, bx2, by2 = self.box
        cx1, cy1, cx2, cy2 = self._eye_box
        self._roi_overlap = not (bx2 <= cx1 or cx2 <= bx1 or by2 <= cy1 or cy2 <= by1)
        self._eye_bg = self.body.crop(self._eye_box)
        self._eye_mrgba = self._body_mrgba[cy1:cy2, cx1:cx2].copy()
        self._eye_dirty = False
        self._last_blink_step = 0
        # 采样坐标与网格均以像素中心对齐。只在窗口缩放时创建。
        # 只限制骨骼采样网格，最终输出仍与窗口及视差图层逐像素对齐。
        w = min(size[0], 720)
        h = round(size[1] * w / size[0])
        self.grid_size = w, h
        self.uv = np.empty((h, w, 2), dtype='float32')
        self.scale = image.width / 470
        yy, xx = np.indices((h, w), dtype='float32')
        self.rest = (np.stack([xx, yy], axis=2) + 0.5) * (image.width / w) - 0.5
        rows, cols = 148, 94
        y, x = np.indices((rows, cols), dtype='float32')
        self.x = (x + 0.5) * (470 / cols)
        self.y = (y + 0.5) * (470 * h / w / rows)
        self.weights = self._weights()

    def _separate(self):
        scale = self.body.width / 470
        mask = Image.new('L', self.body.size)

        def path(points):
            return [round(v * scale) for v in points]

        ImageDraw.Draw(mask).polygon(path(self.part.outline), fill=255)
        x1, y1, x2, y2 = mask.getbbox()
        pad = round(26 * scale)
        self.box = (
            max(0, x1 - pad),
            max(0, y1 - pad),
            min(self.body.width, x2 + pad),
            min(self.body.height, y2 + pad),
        )
        sprite = Image.new('RGBA', self.body.size)
        sprite.paste(self.body, mask=mask)
        self.sprite = sprite.crop(self.box)
        self.pivot = tuple(p * scale - o for p, o in zip(self.part.pivot, self.box))
        backing = Image.new('RGBA', self.body.size)
        color = '#fcede7' if self.name == 'starlight' else '#381d2d'
        ImageDraw.Draw(backing).polygon(path(self.part.backing), fill=color)
        if self.name == 'collect':
            ImageDraw.Draw(backing).polygon(
                path((344, 169, 370, 179, 395, 214, 400, 239, 348, 227)), fill='#fdeae5'
            )
        self.body.paste(backing, mask=mask)

    def _weights(self):
        x, y = self.x, self.y

        def patch(cx, cy, rx, ry):
            return smooth(1 - ((x - cx) / rx) ** 2 - ((y - cy) / ry) ** 2)

        neck = smooth((462 - y) / 92)
        if self.name == 'wishes':
            return {
                'head': neck,
                'arm': smooth((y - 426) / 154) * smooth((382 - x) / 130),
                'fringe': patch(214, 383, 86, 93),
                'rear': patch(432, 321, 59, 81),
                'cloth': patch(322, 668, 254, 140),
                'tie': patch(409, 585, 135, 132),
                'bobble': patch(399, 454, 57, 93),
            }
        if self.name == 'starlight':
            # 抬起的手处于脸前，不能继承头部转动。
            hand = smooth((x - 318) / 32) * smooth((y - 353) / 31) * smooth((648 - y) / 120)
            return {
                'head': neck * (1 - hand),
                'arm': hand,
                'fringe': patch(253, 596, 94, 204),
                'rear': patch(42, 531, 108, 212),
                'cloth': patch(260, 635, 226, 117),
                'tie': patch(72, 385, 89, 74),
                'bobble': patch(292, 718, 112, 149),
            }
        return {
            'head': neck,
            'arm': smooth((y - 450) / 172) * smooth((x - 154) / 65) * smooth((379 - x) / 54),
            'fringe': patch(62, 407, 82, 146),
            'rear': patch(396, 421, 151, 146),
            'cloth': patch(274, 665, 159, 138),
            'tie': patch(111, 582, 91, 121),
            'bobble': patch(406, 658, 90, 164),
        }

    def _pose(self, t):
        x, y = self.x, self.y
        # 呼吸推动肩线，手臂、布料和发梢依次滞后。阵风叠加较慢的身体重心变化。
        breath = sin(1.86 * t)
        sway = sin(1.43 * t)
        wind = 0.73 * sin(2.48 * t) + 0.27 * sin(4.25 * t)
        lag = 0.76 * sin(2.48 * t - 0.72) + 0.24 * sin(4.25 * t - 1)
        u = np.full_like(x, -2.7 * sway)
        v = breath * 3.3 * smooth((718 - y) / 260)

        def joint(label, cx, cy, angle, dx=0.0, dy=0.0):
            # 反向求取每个骨骼的纹理位置，再按权重混合。
            a = angle * pi / 180
            s, c = sin(a), cos(a) - 1
            w = self.weights[label]
            u[:] += w * ((x - cx) * c + (y - cy) * s - dx)
            v[:] += w * ((y - cy) * c - (x - cx) * s - dy)

        joint('head', 226, 398, 1.38 * sin(1.43 * t - 0.35), 0, 1.15 * sin(1.86 * t - 0.4))
        arm = sin(1.86 * t - 0.5)
        if self.name == 'starlight':
            joint('arm', 434, 621, 3.25 * arm + 1.1 * sway, 1.2 * arm, -3.7 * arm)
            joint('fringe', 202, 414, -2.8 * wind)
            joint('rear', 85, 359, 3.7 * lag)
            joint('tie', 81, 360, 6 * wind)
            joint('bobble', 259, 570, -4.3 * lag)
        elif self.name == 'wishes':
            joint('arm', 224, 462, 3.3 * arm, 0, -3.2 * arm)
            joint('fringe', 151, 296, 5.5 * lag, 1.2 * lag, -3 * wind)
            joint('rear', 384, 260, 5.3 * wind)
            joint('tie', 367, 515, -4.7 * lag)
            joint('bobble', 411, 357, 4.7 * sin(1.86 * t - 0.94), 0, 2.6 * lag)
        else:
            joint('arm', 255, 475, 3.8 * arm)
            joint('fringe', 89, 309, 5.6 * lag)
            joint('rear', 274, 304, -4 * wind, 7 * lag, -3.2 * lag)
            joint('tie', 103, 502, -6 * wind)
            joint('bobble', 301, 464, 2.2 * sin(1.86 * t - 1))
        joint('cloth', 217, 510, 1.85 * lag, 0, 3.5 * wind)
        return np.stack((u, v), axis=2) * self.scale

    def render(self, t):
        phase = 2.12 * t - 0.55 if self.name == 'starlight' else 2.48 * t - 0.75
        angle = self.part.degrees * (0.78 * sin(phase) + 0.22 * sin(phase * 1.74))
        piece = self.sprite.rotate(angle, resample=Image.Resampling.BILINEAR, center=self.pivot)
        amount = eyelid(t)
        if self._roi_overlap:
            source = self.body.copy()
            blink(source, self.name, amount)
            source.alpha_composite(piece, self.box[:2])
            rgba = cv2.cvtColor(np.asarray(source), cv2.COLOR_RGBA2mRGBA)
        else:
            bx1, by1, bx2, by2 = self.box
            part_roi = self._part_bg.copy()
            part_roi.alpha_composite(piece, (0, 0))
            self._scratch_mrgba[by1:by2, bx1:bx2] = cv2.cvtColor(
                np.asarray(part_roi), cv2.COLOR_RGBA2mRGBA
            )
            ex1, ey1, ex2, ey2 = self._eye_box
            if amount > 0.0:
                step = max(1, round(min(amount, 1.0) * 16))
                if step != self._last_blink_step or not self._eye_dirty:
                    eye_roi = self._eye_bg.copy()
                    for stamp, left, top in blink_stamps(self.name, self.body.width, amount):
                        eye_roi.alpha_composite(stamp, (left - ex1, top - ey1))
                    self._scratch_mrgba[ey1:ey2, ex1:ex2] = cv2.cvtColor(
                        np.asarray(eye_roi), cv2.COLOR_RGBA2mRGBA
                    )
                    self._last_blink_step = step
                    self._eye_dirty = True
            elif self._eye_dirty:
                self._scratch_mrgba[ey1:ey2, ex1:ex2] = self._eye_mrgba
                self._last_blink_step = 0
                self._eye_dirty = False
            rgba = self._scratch_mrgba
        uv = cv2.resize(self._pose(t), self.grid_size, dst=self.uv, interpolation=cv2.INTER_CUBIC)
        uv += self.rest
        frame = cv2.remap(rgba, uv, None, cv2.INTER_LINEAR)
        if self.grid_size != self.size:
            frame = cv2.resize(frame, self.size, interpolation=cv2.INTER_LINEAR)
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_mRGBA2RGBA))
