"""任务主页的海报图层。纹理、侧影、套色、人物与前景分别由画布定位。"""

from functools import lru_cache
from pathlib import Path
from time import perf_counter

from PIL import Image, ImageOps, ImageTk

from console.puppet import Puppet

ART = Path(__file__).resolve().parents[1] / 'assets' / 'portraits'
# 文件、宽度、上沿。每张画的留白不同，眼睛大致对齐在菜单上方。
LOOKS = (('wishes', 478, -35), ('starlight', 482, -69), ('collect', 463, -6))


@lru_cache(maxsize=8)
def _load_source_image(name):
    """缓存原始 PNG 解码结果，避免切模式或缩放时反复磁盘解码 1.6MB 图像。"""
    with Image.open(ART / (name + '.png')) as source:
        return source.convert('RGBA')


@lru_cache(maxsize=24)
def _build_sprite_images(name, width, top, scale):
    source = _load_source_image(name)
    w = max(1, round(width * scale))
    picture = source.resize((w, round(w * source.height / source.width)), Image.Resampling.LANCZOS)
    # 限定立绘视口，避免竖向拉长窗口时衣摆从快捷键底栏下露出。
    if name != 'profile':
        picture = picture.crop((0, 0, w, round((664 - top) * scale)))
    alpha = picture.getchannel('A')
    if name == 'profile':
        picture = picture.copy()
        picture.putalpha(alpha.point(lambda a: round(a * 0.83)))
        return (ImageOps.mirror(picture),)
    shadow = Image.new('RGBA', picture.size, '#d82167')
    shadow.putalpha(alpha)
    return (shadow, picture)


@lru_cache(maxsize=16)
def _build_rig_texture(name, size):
    source = _load_source_image(name)
    width = min(source.width, round(size[0] * 1.35))
    height = round(size[1] * width / size[0])
    return source.resize(
        (width, height),
        Image.Resampling.LANCZOS,
        box=(0, 0, source.width, source.width * size[1] / size[0]),
    )


@lru_cache(maxsize=12)
def _get_puppet(name, size):
    texture = _build_rig_texture(name, size)
    return Puppet(name, texture, size)


class Portrait:
    """缓存当前缩放下的静态图像与骨骼实例，只有当前人物持有动画缓冲区。"""

    def __init__(self, view):
        self.view = view
        self.scale = None
        self.cache = {}
        self.rigs = {}
        self.rig = None
        self.live = None
        self.offsets = {}
        view.bind('<Motion>', self.track)
        view.bind('<Leave>', lambda _: self.track())

    def track(self, event=None):
        # 视差只移动海报，不移动菜单命中区。离开画布时恢复到基准坐标。
        v = self.view
        if not v.animated or not hasattr(v, 'origin'):
            return
        dx = dy = 0
        if event is not None:
            x, y = v.origin
            dx = event.x / v.s - x - 290
            dy = event.y / v.s - y - 360
            if abs(dx) > 290 or abs(dy) > 360:
                dx = dy = 0
        for tag, depth in [('profile', -11), ('offset-ink', 2), ('portrait', 5), ('gleam', 14)]:
            px, py = round(v.s * dx * depth / 290), round(v.s * dy * depth / 360)
            ox, oy = self.offsets.get(tag, (0, 0))
            if (ox, oy) != (px, py):
                v.move(tag, px - ox, py - oy)
                self.offsets[tag] = px, py

    def sprites(self, name, width, top=0):
        v = self.view
        if v.s != self.scale:
            self.scale = v.s
            self.cache.clear()
            self.rigs.clear()
            self.rig = None
        if name not in self.cache:
            layers = _build_sprite_images(name, width, top, v.s)
            self.cache[name] = tuple(ImageTk.PhotoImage(layer, master=v) for layer in layers)
        return self.cache[name]

    def layer(self, sprite, tag, x, y):
        v = self.view
        return v.create_image(
            round(x * v.s), round(y * v.s), anchor='nw', image=sprite, tags=tag, state='disabled'
        )

    def draw(self, x, y, index):
        v = self.view
        self.offsets.clear()
        name, width, top = LOOKS[index]
        # 侧影反向看向左侧，保留正面人物的视线空间。
        (profile,) = self.sprites('profile', 352)
        self.layer(profile, 'profile', x - 12, y - 8)
        ink, figure = self.sprites(name, width, top)
        left = x + 566 - width
        self.layer(ink, 'offset-ink', left - 10, y + top + 7)
        self.layer(figure, 'portrait', left, y + top)
        self.begin(name, (figure.width(), figure.height()))
        for px, py, radius in [(52, 344, 14), (71, 323, 6), (533, 108, 19), (508, 124, 7)]:
            v.star(x + px, y + py, radius, '#ffffff', tag='gleam')
        # 斜切底边挡住立绘的截断处，同时给快捷键留出深色衬底。
        h = v.water.height
        v.poly('#ff387f', 0, y + 655, x + 580, y + 623, x + 580, y + 720, 0, h)
        v.poly('#36192f', 0, y + 650, x + 580, y + 694, x + 580, y + 720, 0, y + 720)
        v.poly('#fff7ec', x + 293, y + 678, x + 580, y + 613, x + 580, y + 624)
        v.poly('#ff8ead', x + 366, y + 699, x + 580, y + 648, x + 580, y + 658)
        v.star(x + 537, y + 667, 17, '#fff7ec')
        v.star(x + 556, y + 649, 6, '#fff7ec')

    def begin(self, name, size):
        self.live = None
        if not self.view.animated or self.view.running:
            self.rig = None
            return
        rig_key = (name, size)
        rig = self.rigs.get(rig_key)
        if rig is None:
            rig = _get_puppet(name, size)
            self.rigs[rig_key] = rig
        self.rig = rig
        self.started = perf_counter()
        self.view.water.animate_art = self.animate

    def animate(self, now):
        # 快速切页时先完成菜单入场，再更新人物，避免争用主线程。
        # offset-ink 保持静态套色，消除每帧第二次全尺寸 PhotoImage.paste 开销。
        t = now - self.started
        if t < 0.44 or self.rig is None:
            return
        frame = self.rig.render(t - 0.44)
        if self.live is None:
            self.live = ImageTk.PhotoImage(frame, master=self.view)
            self.view.itemconfigure('portrait', image=self.live)
        else:
            self.live.paste(frame)

    def sweep(self, t):
        # 星光沿右上斜线掠过，光带的尾端加速追上前端。
        v = self.view
        if t >= 0.72:
            v.delete('flare')
            return
        x, y = v.origin
        t /= 0.72
        front = 1 - (1 - t) ** 3
        tail = t**2
        for i, (a, b, thickness, color) in enumerate(
            [(463, 96, 13, '#fff9f2'), (432, 77, 4, '#ffe4eb'), (493, 111, 3, '#ff477d')]
        ):
            points = (
                x + 567 * tail,
                y + a + (b - a) * tail,
                x + 567 * front,
                y + a + (b - a) * front,
                x + 560 * tail,
                y + a + (b - a) * tail + thickness * (front - tail),
            )
            tag = 'trail' + str(i)
            if v.find_withtag(tag):
                v.coords(tag, *[round(n * v.s) for n in points])
            else:
                v.poly(color, *points, tag=('flare', tag))
                v.tag_lower(tag, 'menu')
