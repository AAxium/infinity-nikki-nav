"""星海立绘的眼睑与睫毛。曲线坐标以原稿 941 像素宽为基准。"""

from dataclasses import dataclass
from functools import lru_cache
from math import pi, sin

from PIL import Image, ImageDraw


@dataclass(frozen=True)
class _Eye:
    # 遮片沿刘海和脸部边缘走。曲线从内眼角指向外眼角，以免两眼方向倒置。
    matte: tuple
    upper: tuple
    lower: tuple
    shut: tuple
    weight: float


_PARAMETERS = [(i / 24, 1 - i / 24) for i in range(25)]

# fmt: off
_EYES = {
    'wishes': (
        _Eye(
            (437, 602, 432, 589, 444, 573, 458, 564, 466, 562, 478, 546, 491, 536, 509, 527, 514, 524, 523, 519,
             539, 522, 547, 529, 538, 537, 553, 534, 568, 547, 558, 594, 491, 622, 450, 613),
            (550, 556, 499, 522, 452, 600), (550, 556, 521, 640, 452, 600),
            (548, 577, 509, 617, 454, 599), 11,
        ),
        _Eye(
            (646, 513, 648, 493, 661, 480, 677, 471, 688, 470, 692, 481, 705, 472, 717, 473, 728, 490, 730, 510,
             717, 547, 665, 560, 650, 545),
            (651, 509, 685, 463, 719, 500), (651, 509, 678, 586, 719, 500),
            (653, 535, 686, 557, 716, 525), 9,
        ),
    ),
    'starlight': (
        _Eye(
            (432, 503, 455, 489, 476, 484, 502, 479, 512, 483, 518, 478, 529, 473, 549, 474, 559, 480, 566, 493, 558, 507,
             574, 513, 550, 559, 460, 548),
            (551, 518, 508, 482, 450, 505), (551, 518, 522, 589, 450, 505),
            (540, 537, 482, 561, 450, 510), 12,
        ),
        _Eye(
            (627, 550, 638, 529, 648, 531, 661, 519, 676, 522, 678, 534, 677, 543, 671, 578, 665, 595,
             648, 591, 628, 585),
            (635, 553, 650, 527, 676, 548), (635, 553, 655, 632, 676, 548),
            (635, 569, 648, 593, 667, 586), 8,
        ),
    ),
    'collect': (
        _Eye(
            (180, 507, 190, 487, 190, 457, 196, 439, 210, 432, 224, 431, 239, 452, 243, 486, 224, 505,
             196, 513),
            (234, 466, 213, 438, 191, 463), (234, 466, 206, 554, 191, 463),
            (234, 488, 215, 511, 188, 502), 8,
        ),
        _Eye(
            (306, 480, 322, 467, 321, 444, 339, 432, 357, 439, 383, 450, 397, 469, 419, 485, 438, 516,
             420, 531, 367, 534, 319, 522),
            (320, 479, 368, 445, 419, 506), (320, 479, 364, 563, 419, 506),
            (322, 508, 371, 539, 418, 508), 12,
        ),
    ),
}
# fmt: on


def _arc(path, target, amount):
    # 开合时控制点在张眼和闭眼之间插值，用二次贝塞尔曲线描出眼睑。
    x0, y0, x1, y1, x2, y2 = [a + (b - a) * amount for a, b in zip(path, target)]
    return [
        (u * u * x0 + 2 * u * t * x1 + t * t * x2, u * u * y0 + 2 * u * t * y1 + t * t * y2)
        for t, u in _PARAMETERS
    ]


_BLINK_STEPS = 16


def _eye_rect(eye, width):
    scale = width / 941
    left = int(min(eye.matte[::2]) * scale) - 2
    top = int(min(eye.matte[1::2]) * scale) - 2
    right = int(max(eye.matte[::2]) * scale) + 3
    bottom = int(max(eye.matte[1::2]) * scale) + 3
    return left, top, right, bottom


def eye_bounds(name, width):
    """返回指定立绘宽度的双眼外接包围盒 (left, top, right, bottom)。"""
    rects = [_eye_rect(eye, width) for eye in _EYES[name]]
    return (
        min(r[0] for r in rects),
        min(r[1] for r in rects),
        max(r[2] for r in rects),
        max(r[3] for r in rects),
    )


@lru_cache(maxsize=192)
def _render_eye_stamps(name, width, step):
    """按量化开合步进缓存双眼 4× 超采样印章，避免逐帧重复栅格化。"""
    amount = step / _BLINK_STEPS
    skin = '#fcefe9' if name == 'wishes' else '#fcede7'
    scale = width / 941
    ratio = 4
    stamps = []
    for eye in _EYES[name]:
        left, top, right, bottom = _eye_rect(eye, width)

        def local(points):
            return [((x * scale - left) * ratio, (y * scale - top) * ratio) for x, y in points]

        upper = _arc(eye.upper, eye.shut, amount)
        lower = _arc(eye.lower, eye.shut, amount)
        layer = Image.new('RGBA', ((right - left) * ratio, (bottom - top) * ratio))
        pen = ImageDraw.Draw(layer)
        pen.polygon(local(zip(eye.matte[::2], eye.matte[1::2])), fill=skin)
        if amount < 1:
            # 眼球和瞳孔不缩放，只从眼睑之间露出原画。
            pen.polygon(local(upper + lower[::-1]), fill=(0, 0, 0, 0))
            pen.line(local(lower[5:15]), fill='#91475a', width=max(1, round(scale * ratio * 1.5)))

        ink = '#3a1d2d'
        direction = 1 if upper[-1][0] > upper[0][0] else -1
        w = eye.weight * (1 - 0.32 * amount)
        rim = []
        for i, (x, y) in enumerate(upper):
            t = i / 24
            sw = w * (sin(pi * t) ** 0.8 + 0.7 * t * t)
            rim.append((x, y - sw))
        tip = (upper[-1][0] + direction * w * 0.85, upper[-1][1] - w * 0.86)
        pen.polygon(local(upper + [tip] + rim[::-1]), fill=ink)
        for i in (17, 21):
            x, y = rim[i]
            end_y = rim[i + 3][1] + (rim[i + 3][1] - y) * 0.55 - w * 0.76
            pen.polygon(local([(x, y + 1), (x + direction * w * 1.45, end_y), upper[i + 2]]), fill=ink)
        crease = [(x, y - 6) for x, y in rim[3:18]]
        pen.line(local(crease), fill='#d29c9c', width=max(1, round(scale * ratio * 1.15)))
        stamp = layer.resize((right - left, bottom - top), Image.Resampling.BOX)
        stamps.append((stamp, left, top))
    return tuple(stamps)


def blink_stamps(name, width, amount):
    """返回量化后的缓存眼睑印章列表 ((PIL.Image, left, top), ...)。"""
    clamped = min(max(float(amount), 0.0), 1.0)
    if clamped <= 0.0:
        return ()
    step = max(1, round(clamped * _BLINK_STEPS))
    return _render_eye_stamps(name, int(width), step)


def blink(image, name, amount, offset=(0, 0)):
    """在 RGBA 立绘（或偏移子 ROI）上绘制一次眼睑姿态。0 为原画，1 为完全闭眼。"""
    if len(offset) == 3:
        ox, oy, full_width = offset
    elif len(offset) == 2:
        ox, oy = offset
        full_width = image.width
    else:
        raise ValueError(f'offset 必须为 2 元组或 3 元组: {offset!r}')
    for stamp, left, top in blink_stamps(name, full_width, amount):
        image.alpha_composite(stamp, (left - ox, top - oy))
