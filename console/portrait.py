"""任务主页的海报图层。纹理、侧影、套色、人物与前景分别由画布定位。"""

from pathlib import Path

from PIL import Image, ImageOps, ImageTk

ART = Path(__file__).resolve().parents[1] / 'assets' / 'portraits'
# 文件、宽度、上沿。每张画的留白不同，眼睛大致对齐在菜单上方。
LOOKS = (('wishes', 478, -35), ('starlight', 482, -69), ('collect', 463, -6))


class Portrait:
    """缓存当前缩放下的 Tk 图像，切换时只移动图层，不逐帧重采样。"""

    def __init__(self, view):
        self.view = view
        self.scale = None
        self.cache = {}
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
        if name not in self.cache:
            with Image.open(ART / (name + '.png')) as source:
                w = max(1, round(width * v.s))
                picture = source.resize(
                    (w, round(w * source.height / source.width)), Image.Resampling.LANCZOS
                )
            # 限定立绘视口，避免竖向拉长窗口时衣摆从快捷键底栏下露出。
            if name != 'profile':
                picture = picture.crop((0, 0, w, round((664 - top) * v.s)))
            alpha = picture.getchannel('A')
            if name == 'profile':
                picture.putalpha(alpha.point(lambda a: round(a * 0.83)))
                layers = (ImageOps.mirror(picture),)
            else:
                shadow = Image.new('RGBA', picture.size, '#d82167')
                shadow.putalpha(alpha)
                layers = (shadow, picture)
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
