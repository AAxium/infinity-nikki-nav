"""星海界面的矢量水面、折光和随时间漂浮的气泡。坐标以 720 高的窗口为基准。"""

import math
from random import Random
from time import perf_counter

from console.glass import paint_glass

INK = '#3c213b'
BERRY = '#c62b69'
PETAL = '#ff84b1'
ROSE = '#ef508b'
PAPER = '#ffffff'
MUTED = '#74546a'
BLUSH = '#fff0f6'


class Tide:
    """海面只在布局变化时重绘。动画只更新花瓣、水波和气泡。"""

    TARGET_FRAME_MS = 42
    MIN_IDLE_YIELD_MS = 16
    MAX_BACKOFF_MS = 250

    def __init__(self, view, width, height, edge):
        self.view = view
        self.particles = []
        self.rollers = []
        self.height = height
        self.edge = edge
        self.job = None
        self.animate_art = None
        self.paint(width)
        if not getattr(view, 'animation_paused', False):
            self.drift()

    @classmethod
    def _next_delay_ms(cls, elapsed_ms):
        """计算下一帧间隔：始终保留 >= 16ms 空闲让出，超预算时自适应退避防止 Tk 事件循环饿死。"""
        if elapsed_ms <= cls.TARGET_FRAME_MS - cls.MIN_IDLE_YIELD_MS:
            return max(cls.MIN_IDLE_YIELD_MS, cls.TARGET_FRAME_MS - round(elapsed_ms))
        return min(cls.MAX_BACKOFF_MS, max(cls.MIN_IDLE_YIELD_MS, round(elapsed_ms)))

    def shore(self, t):
        size = 323 if self.view.page else 532
        return self.edge + size * (0.115 - 0.106 * t - 0.425 * t * t + 0.036 * math.sin(7 * t))

    def paint(self, width):
        v, h = self.view, self.height
        paint_glass(v, width, h)
        rng = Random(15)
        self.petals = []
        for i in range(17):
            item = v.poly(
                ('#fff7ec', '#ffe1ec', '#ffccdd')[i % 3], 0, 0, 1, 0, 1, 1, smooth=True, tag='petal'
            )
            self.petals.append(
                (item, rng.random(), rng.uniform(0.06, 0.94), rng.uniform(5, 14), rng.uniform(12, 27))
            )
        self.flow(0)
        for i in range(3):
            path = []
            for n in range(81):
                t = n / 80
                path.extend([self.shore(t) - 64 + i * 15 + 18 * math.sin(t * 8 + i), h * t])
            item = v.line(('#ffbdd4', '#fff9f6', '#fff1ea')[i], *path)
            self.rollers.append((item, i * 1.7, 0))
        self.bubbles(rng)
        if v.page:
            self.brand()

    def flow(self, now):
        v = self.view
        for item, seed, lane, size, speed in self.petals:
            t = (seed + now * speed / (self.height + 60)) % 1
            phase = now * 0.8 + seed * 42
            cy = t * (self.height + 60) - 30
            cx = self.edge * lane + 40 * math.sin(phase * 0.65) - 90 * (t - 0.5)
            angle = phase * 0.65 + math.sin(phase)
            dx, dy = math.cos(angle) * size, math.sin(angle) * size
            fold = 0.5 + 0.35 * math.cos(phase * 1.8)
            coords = []
            for u, z in [(-1, 0), (-0.1, -0.9), (1, -0.5), (0.68, 0), (1, 0.55), (-0.1, 0.75)]:
                coords.extend(
                    (round(v.s * (cx + dx * u - dy * z * fold)), round(v.s * (cy + dy * u + dx * z * fold)))
                )
            v.coords(item, *coords)

    def brand(self):
        v = self.view
        if v.page:
            x, y = 55, 69
            ink, accent = INK, PAPER
        else:
            x, y = 38, 45
            ink, accent = PAPER, INK
            v.poly('#ec216a', 0, 22, 234, 9, 183, 73, 0, 91)
            v.poly(INK, 0, 10, 221, 10, 194, 72, 0, 78)
        v.ring(x, y, 18, ink, 1.5)
        v.poly(ink, x - 20, y + 21, x - 6, y - 5, x + 20, y - 21, x + 5, y + 6)
        v.poly(accent, x - 12, y + 13, x - 2, y - 1, x + 3, y + 2)
        v.star(x + 18, y + 14, 8, '#ffe8a7')
        v.text(x + 33, y - 9, '星海导航', 23, ink)
        v.text(x + 34, y + 15, 'I N F I N I T Y   N I K K I', 9, ink, latin=True)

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

    def drift(self):
        v = self.view
        if not v.animated or getattr(v, 'animation_paused', False):
            self.job = None
            return
        now = perf_counter()
        self.flow(now)
        for i, (item, phase, old) in enumerate(self.rollers):
            offset = round(v.s * 14 * math.sin(now * 1.14 + phase))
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
        if self.animate_art and getattr(v, 'transition', None) is None:
            self.animate_art(now)
        if not v.animated or getattr(v, 'animation_paused', False):
            self.job = None
            return
        elapsed_ms = (perf_counter() - now) * 1000.0
        delay = self._next_delay_ms(elapsed_ms)
        self.job = v.after(delay, self.drift)

    def resume(self):
        if self.job is None and self.view.animated and not getattr(self.view, 'animation_paused', False):
            self.drift()

    def stop(self):
        if self.job:
            self.view.after_cancel(self.job)
            self.job = None
