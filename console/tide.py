"""星海界面的矢量水面、折光和随时间漂浮的气泡。坐标以 720 高的窗口为基准。"""

import math
from random import Random
from time import perf_counter

INK = '#3c213b'
GOLD = '#f5cd8c'
BERRY = '#c62b69'
PETAL = '#ff84b1'
ROSE = '#ef508b'
PAPER = '#ffffff'
MUTED = '#74546a'
BLUSH = '#fff0f6'


def blend(a, b, t):
    return '#' + ''.join(
        f'{round(int(a[i : i + 2], 16) * (1 - t) + int(b[i : i + 2], 16) * t):02x}' for i in (1, 3, 5)
    )


class Tide:
    """海面只在布局变化时重绘。轻量动画只移动水珠和星点。"""

    def __init__(self, view, width, height, edge):
        self.view = view
        self.particles = []
        self.rollers = []
        self.height = height
        self.edge = edge
        self.job = None
        self.paint(width)
        self.drift()

    def shore(self, t):
        size = 323 if self.view.page else 532
        return self.edge + size * (0.115 - 0.106 * t - 0.425 * t * t + 0.036 * math.sin(7 * t))

    def paint(self, width):
        v, h, edge = self.view, self.height, self.edge
        # 倾斜光带形成水下的深浅渐变，窄窗口沿用相同的折射方向。
        colors = ('#fff0f5', '#ffbdd1', '#ff90b8', '#fa6ea1', '#d14478')
        depth = h + 0.39 * edge
        for i in range(220):
            y = -0.39 * edge + depth * i / 220
            j = i // 55
            color = blend(colors[j], colors[j + 1], (i % 55) / 55)
            bottom = y + depth / 220 + 2
            v.poly(color, 0, y, edge * 1.5, y + 0.39 * edge, edge * 1.5, bottom + 0.39 * edge, 0, bottom)
        # 水面碎光和斜射光束。
        rng = Random(15)
        # 折射线由亮到暗收窄，避开左上角的标识。
        for u, span, reach in (
            (0.63, 0.08, 0.14),
            (0.75, 0.16, 0.22),
            (0.98, 0.025, 0.23),
            (1.05, 0.12, 0.19),
        ):
            for i in range(18):
                t = i / 18
                x = (u - t * reach * 1.6) * edge
                y = t * reach * h
                c = blend('#fff2ed', '#ffafca', t)
                v.poly(c, x, y, x + span * edge * (1 - t), y, (u - 1.6 * reach) * edge, reach * h)
        for _ in range(77):
            x = rng.uniform(-65, 1.25 * edge)
            y = rng.uniform(-8, 33)
            length = rng.uniform(9, 99)
            v.poly(
                rng.choice(('#ffdee5', '#fff9f3', '#ffc4da')),
                x,
                y,
                x + length * 0.4,
                y - 5,
                x + length,
                y - 8,
                x + length * 0.52,
                y - 2,
            )
        # 近处暗涌和远处波纹。
        v.poly(
            '#ce3673', 0, h * 0.78, edge * 0.37, h * 0.88, edge * 0.91, h * 0.64, edge, h, 0, h, smooth=True
        )
        for c, dy in [('#e9498c', -15), ('#d7377c', -5), ('#b82768', 20)]:
            v.poly(
                c,
                -100,
                h + 120,
                -100,
                h * 0.82 + dy,
                edge * 0.3,
                h + dy,
                edge * 0.91,
                h * 0.67 + dy,
                edge,
                h + 120,
                smooth=True,
            )
        for i in range(3):
            v.line(
                '#ff7eb4',
                -5,
                h - 122 + 13 * i,
                edge * 0.29,
                h + 10,
                edge * 0.94,
                h - 218 + 12 * i,
                smooth=True,
            )
        # 海岸线由宽窄变化的五条弧线组成，曲率按页面宽度变化。
        for color, offset, amplitude, phase in [
            ('#fa72a2', -43, 31, 2.3),
            ('#ffa6c3', -32, 18, 2),
            ('#ffdae7', -19, 23, 3.8),
            ('#fff0f5', -5, 15, 3),
            (PAPER, 6, 12, 0),
        ]:
            path = []
            for n in range(81):
                t = n / 80
                path.extend([self.shore(t) + offset + amplitude * math.sin(t * 8 + phase), h * t])
            item = v.poly(color, *path, width + 180, h, width + 180, 0)
            self.rollers.append((item, phase, 0))
        for i in range(2):
            path = []
            for n in range(81):
                t = n / 80
                path.extend([self.shore(t) - 42 + i * 44 + 19 * math.sin(t * 9 + i), h * t])
            item = v.line(('#ffffff', '#ffb7ce')[i], *path)
            self.rollers.append((item, i, 0))
        # 右下角浅水纹。
        for index, color in enumerate(('#fff1f6', '#ffdfeb', '#ffc2d9')):
            offset = 25 * index
            v.poly(
                color,
                width - 620 + offset * 5,
                h + 85,
                width - 345 + offset * 3,
                h - 57 + offset,
                width - 50,
                h - 13 + offset,
                width + 42,
                h - 173 + offset,
                width + 98,
                h + 97,
                smooth=True,
            )
        self.bubbles(rng)
        self.brand()

    def brand(self):
        v = self.view
        x, y = 55, 69
        v.ring(x, y, 18, INK, 1.5)
        v.poly(INK, x - 20, y + 21, x - 6, y - 5, x + 20, y - 21, x + 5, y + 6)
        v.poly(PAPER, x - 12, y + 13, x - 2, y - 1, x + 3, y + 2)
        v.star(x + 18, y + 14, 8, '#ffe8a7')
        v.text(88, 60, '星海导航', 23, INK)
        v.text(89, 84, 'I N F I N I T Y   N I K K I', 10, INK, latin=True)

    def bubbles(self, rng):
        v, h = self.view, self.height
        for i in range(37):
            t = rng.uniform(0.145, 0.88)
            x = rng.uniform(0.025, 0.92) * self.shore(t)
            y = t * h
            r = rng.choice([1.4, 1.8, 2.6, 3, 4, 6, 10])
            if 0.2 < t < 0.74:
                if i % 3 == 0:
                    x = self.shore(t) - rng.uniform(60, 93)
                else:
                    x = rng.uniform(15, 50)
                    r = min(4, r)
            if (x < 64 and 0.57 < t < 0.73) or (v.page and math.hypot(x - 150, y - h * 0.46) < 130):
                continue
            if not v.page and math.hypot(x - 286, y - h * 0.78) < 74:
                continue
            tag = f'drop{i}'
            if i % 7 == 0:
                v.star(x, y, max(4, r), PAPER, tag=tag)
            elif r < 4:
                v.ring(x, y, r, '#ffe8ee', fill='#ffe8ee', tag=tag)
            else:
                v.ring(x, y, r, '#ffdfef', tag=tag)
                v.arc(x, y, r - 1, 85, 64, 'white', 1.6, tag=tag)
                v.arc(x, y, r - 1, 260, 38, '#fff0f6', 1, tag=tag)
            self.particles.append((tag, rng.uniform(0.35, 1.1), rng.random() * 6, 0, 0))
        # 高光掠过水面时呈现的几个较大气泡。
        for i, (u, t, r) in enumerate(
            ((0.84, 0.133, 20), (0.121, 0.798, 25), (0.51, 0.842, 11), (0.137, 0.207, 12))
        ):
            x, y = u * self.shore(t), t * h
            if v.page and i == 0:
                x -= 32
            tag = f'pearl{i}'
            v.ring(x, y, r, '#ffe7f0', 1.2, tag=tag)
            v.arc(x, y, r - 3, 86, 62, PAPER, 2.7, tag=tag)
            v.arc(x, y, r - 2, 245, 71, '#ffbdd9', 1.9, tag=tag)
            v.ring(x - r * 0.66, y - r * 0.24, 1.8, PAPER, fill=PAPER, tag=tag)
            v.star(x + r * 0.78, y - r * 0.68, r * 0.34, PAPER, tag=tag)
            self.particles.append((tag, 0.63, i * 1.9, 0, 0))

    def compass(self, x, y):
        v = self.view
        v.ring(x, y, 58, '#ffe6ee')
        v.ring(x, y, 51, '#ff9fc6')
        for i in range(36):
            v.arc(x, y, 55, i * 10, 1.35, '#ffe6ef', 2)
        v.line(
            '#ffc6dd',
            x - 95,
            y + 50,
            x - 115,
            y + 34,
            x - 23,
            y - 5,
            x + 122,
            y - 54,
            x + 93,
            y - 23,
            x + 51,
            y + 5,
            smooth=True,
        )
        v.star(x - 66, y + 18, 6, PAPER)
        v.star(x + 75, y - 26, 5, PAPER)
        self.needle_center = (x, y)
        self.needles = [v.poly(PAPER if i % 2 == 0 else '#ffbdd5', 0, 0, 1, 0, 1, 1) for i in range(8)]
        v.itemconfigure(self.needles[0], fill=GOLD)
        v.itemconfigure(self.needles[1], fill='#fff3ca')
        v.ring(x, y, 11, PAPER, 3, fill=BERRY)
        v.ring(x, y, 4, '#fff0bc', fill='#fff0bc')

    def rotate(self, degrees):
        x, y = self.needle_center
        v = self.view
        for i, face in enumerate(self.needles):
            a = math.radians(degrees + 90 * (i // 2))
            sn, cs = math.sin(a), math.cos(a)
            u = 77 if i < 2 else 62
            d = 12 if i % 2 else -12
            v.coords(
                face,
                *[
                    round(v.s * p)
                    for p in (x, y, x + sn * u, y - cs * u, x + sn * 12 + cs * d, y - cs * 12 + sn * d)
                ],
            )

    def drift(self):
        v = self.view
        if not v.animated:
            return
        now = perf_counter()
        for i, (item, phase, old) in enumerate(self.rollers):
            offset = round(v.s * 5 * math.sin(now * 1.14 + phase))
            if offset != old:
                v.move(item, offset - old, 0)
                self.rollers[i] = (item, phase, offset)
        for i, (tag, speed, phase, dx, dy) in enumerate(self.particles):
            t = now * speed + phase
            x = round(5 * v.s * math.cos(t * 0.83))
            y = round(13 * v.s * math.sin(t))
            if (x, y) != (dx, dy):
                v.move(tag, x - dx, y - dy)
                self.particles[i] = (tag, speed, phase, x, y)
        self.job = v.after(42, self.drift)

    def stop(self):
        if self.job:
            self.view.after_cancel(self.job)
            self.job = None
