"""在应用内绘制樱粉色水面，并对玻璃窗覆盖的区域做高斯模糊。"""

from functools import lru_cache
from math import sin
from random import Random

from PIL import Image, ImageDraw, ImageFilter, ImageTk

FROST = '#fff9fc'


def _fast_blur(image, radius):
    """先降采样 0.5× 再执行高斯模糊，显著降低大核模糊主线程耗时。"""
    w, h = image.size
    if min(w, h) < 64 or radius <= 2:
        return image.filter(ImageFilter.GaussianBlur(radius))
    small = image.resize((max(1, w // 2), max(1, h // 2)), Image.Resampling.BILINEAR)
    blurred = small.filter(ImageFilter.GaussianBlur(radius * 0.5))
    return blurred.resize((w, h), Image.Resampling.BILINEAR)


@lru_cache(maxsize=12)
def _backdrop_cached(w, h, out_w, out_h, daily):
    # 在逻辑坐标下合成并按目标输出尺寸缓存，窗口切换与重复尺寸零开销复用。
    x = (w - 1160) / 2
    left, right = round(x + (367 if daily else 580)), round(x + 1130)
    box = (left, 18, right, h - 18)
    size = (w, h)
    base = Image.new('RGB', (4, 5))
    colors = [
        '#ffb3c6',
        '#fff0d8',
        '#ffabd2',
        '#efb5ff',
        '#ff87aa',
        '#ffc8da',
        '#fff1de',
        '#ffb7c8',
        '#ff659b',
        '#ff96bd',
        '#ffa3c6',
        '#ff9fc6',
        '#e84587',
        '#ff73ae',
        '#d29efa',
        '#ffd4c0',
        '#9d185b',
        '#ee4886',
        '#ff9fc9',
        '#c19ef9',
    ]
    for i, color in enumerate(colors):
        base.paste(color, (i % 4, i // 4, i % 4 + 1, i // 4 + 1))
    base = base.resize(size, Image.Resampling.BICUBIC)
    pen = ImageDraw.Draw(base, 'RGBA')
    rng = Random(23)
    for _ in range(18):
        start = rng.randrange(0, w)
        pen.polygon(
            [
                (start, 0),
                (start + rng.randrange(8, 120), 0),
                (start - rng.randrange(110, 380), rng.randrange(40, 205)),
            ],
            fill=(255, 255, 245, 52),
        )
    # 斜向水流平滑经过窗框，内外使用同一张底图。
    for offset, color in [
        (-65, (255, 255, 255, 46)),
        (-39, (255, 229, 245, 93)),
        (-15, (255, 255, 255, 150)),
        (0, (255, 194, 225, 182)),
        (36, (255, 255, 255, 110)),
        (74, (255, 223, 230, 104)),
    ]:
        path = [
            (left - 50 + offset - 340 * t * t + 60 * sin(5 * t), h * t)
            for t in (i / 100 for i in range(101))
        ]
        pen.polygon(path + [(w, h), (w, 0)], fill=color)
    for i in range(6):
        path = [
            (t * w, h * (0.82 + 0.155 * sin(t * 5 + 0.4 + i * 0.1) + 0.025 * i))
            for t in (k / 160 for k in range(161))
        ]
        pen.polygon(path + [(w, h), (0, h)], fill=(160, 12, 80, 45) if i > 1 else (255, 236, 243, 70))
        pen.line(path, fill=(255, 255, 255, 158), width=1)
    for i in range(55):
        cx, cy = rng.randint(0, w), rng.randint(0, h)
        r = rng.choice([2, 3, 5, 13, 20, 38, 57])
        pen.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 245, 26), outline=(255, 255, 255, 82))
    for i in range(3):
        pen.ellipse(
            (left - 200 + i * 15, -270 + i * 8, right + 165, h * 0.55 + i * 23),
            outline=(255, 255, 255, 147),
            width=1,
        )
    if not daily:
        # 漫画网点与斜向留白贯穿玻璃底图，避免人物后方的水面过亮。
        pen.polygon([(0, 0), (left + 80, 0), (left - 20, h), (0, h)], fill=(255, 51, 127, 114))
        for i in range(0, left, 10):
            for j in range(0, h, 10):
                r = min(3, (260 - i + 80 * sin(j / 61)) / 76)
                if r > 0.45:
                    cx = i + (j // 10 % 2) * 5
                    pen.ellipse((cx - r, j - r, cx + r, j + r), fill=(255, 252, 239, 145))
        for start, end, thickness in [(85, -135, 20), (437, 58, 9), (508, 113, 52), (563, 287, 14)]:
            pen.polygon(
                [(0, start), (left, end), (left, end + thickness), (0, start + thickness * 1.5)],
                fill=(255, 247, 237, 208),
            )
    mask = Image.new('L', size)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=36, fill=255)
    shadow = _fast_blur(mask, 16)
    result = Image.composite(Image.new('RGB', size, '#aa3e79'), base, shadow.point(lambda n: n // 4))
    blurred = _fast_blur(base, 22)
    # 增强面板中心的乳白色，边缘保留水波的折射色。
    veil = Image.new('L', size, 126)
    ImageDraw.Draw(veil).rounded_rectangle((left + 32, 68, right - 33, h - 48), 62, fill=237)
    veil = _fast_blur(veil, 40)
    glass = Image.composite(Image.new('RGB', size, FROST), blurred, veil)
    result.paste(glass, mask=mask)
    rim = ImageDraw.Draw(result, 'RGBA')
    rim.rounded_rectangle(box, 36, outline=(255, 255, 255, 232), width=2)
    rim.rounded_rectangle((left + 4, 22, right - 4, h - 22), 32, outline=(255, 255, 255, 110))
    rim.line((left + 38, 91, right - 38, 91), fill=(255, 255, 255, 205))
    return result.resize((out_w, out_h), Image.Resampling.BILINEAR)


def backdrop(width, height, scale, daily):
    return _backdrop_cached(
        round(width),
        round(height),
        max(1, round(width * scale)),
        max(1, round(height * scale)),
        bool(daily),
    )


def paint_glass(view, width, height):
    key = (width, height, view.s, view.page)
    if getattr(view, 'glass_size', None) != key:
        view.glass_image = ImageTk.PhotoImage(backdrop(*key), master=view)
        view.glass_size = key
    view.create_image(0, 0, anchor='nw', image=view.glass_image, tags='frost')
