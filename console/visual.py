"""星海导航的桌面绘制、动效和原生表单。"""

import sys
import tkinter as tk
from math import pi, sin
from time import perf_counter
from tkinter import ttk

from console.glass import FROST
from console.tide import BERRY, BLUSH, INK, MUTED, PAPER, PETAL, ROSE, Tide

FONT = 'Microsoft YaHei UI' if sys.platform == 'win32' else 'Noto Sans CJK SC'
LATIN = 'Arial' if sys.platform == 'win32' else 'DejaVu Sans'
DEEP = '#982757'
OFF = '#f4e6ec'
START = BERRY
STOP = '#8e1840'


def theme(root):
    root.animated = True
    style = ttk.Style(root)
    style.theme_use('clam')
    style.layout('TNotebook.Tab', [])
    style.configure('TNotebook', borderwidth=0, tabmargins=0, background=PAPER)
    style.configure('.', font=(FONT, -14), background=FROST, foreground=INK)
    style.configure('TLabel', background=FROST)
    style.configure(
        'TButton',
        background=BLUSH,
        foreground=DEEP,
        padding=(10, 7),
        borderwidth=0,
        font=(FONT, -14, 'bold'),
        anchor='center',
    )
    style.map(
        'TButton',
        background=[('disabled', OFF), ('pressed', '#ffbdd6'), ('active', '#ffdeed')],
        foreground=[('disabled', MUTED)],
    )
    for style_name, color, size in [('Action', START, 21), ('Cancel', STOP, 16), ('Primary', BERRY, 14)]:
        name = style_name + '.TButton'
        style.configure(name, background=color, foreground=PAPER, font=(FONT, -size, 'bold'))
        style.map(name, background=[('disabled', OFF), ('pressed', INK), ('active', color)])
    style.configure('Guide.TButton', foreground=DEEP, background=FROST, padding=0)
    style.map(
        'Guide.TButton', foreground=[('disabled', MUTED), ('active', BERRY)], background=[('active', PAPER)]
    )
    for name in ('TEntry', 'TCombobox'):
        style.configure(
            name,
            padding=4,
            fieldbackground=BLUSH,
            arrowcolor=DEEP,
            bordercolor=BLUSH,
            lightcolor=BLUSH,
            darkcolor=BLUSH,
            insertcolor=BERRY,
        )
        style.map(name, bordercolor=[('focus', PETAL)], fieldbackground=[('readonly', '#ffe4ef')])
    style.configure('TCheckbutton', background=FROST, font=(FONT, -14), indicatorcolor=BLUSH)
    style.map('TCheckbutton', indicatorcolor=[('selected', BERRY)], background=[('active', PAPER)])
    root.option_add('*Font', (FONT, -14))
    root.option_add('*TCombobox*Listbox.font', (FONT, -14))


class Readout(ttk.Frame):
    """显示可选择、复制的运行消息，内容溢出时显示滚动条。"""

    def __init__(self, parent, variable, color=INK, background=BLUSH):
        super().__init__(parent)
        self.box = tk.Text(
            self,
            wrap='char',
            bd=0,
            highlightthickness=0,
            bg=background,
            fg=color,
            padx=0 if background in (PAPER, FROST) else 12,
            pady=5,
            width=1,
            height=1,
            font=(FONT, -14),
        )
        bar = ttk.Scrollbar(self, command=self.box.yview)
        bar.pack(side='right', fill='y')
        self.box.pack(fill='both', expand=True)

        def scroll(first, last):
            bar.set(first, last)
            if float(first) == 0 and float(last) == 1:
                bar.pack_forget()
            elif not bar.winfo_manager():
                bar.pack(side='right', fill='y', before=self.box)

        def update_text(*_):
            self.box.configure(state='normal')
            self.box.delete('1.0', 'end')
            self.box.insert('1.0', variable.get())
            self.box.configure(state='disabled')
            self.box.yview_moveto(0)

        self.box.configure(yscrollcommand=scroll)
        variable.trace_add('write', update_text)
        update_text()


class OceanPage(tk.Canvas):
    """两页共享顶栏、水面和生命周期。仅让可见页面持有动画计时器。"""

    def __init__(self, tabs, page):
        super().__init__(tabs, background=PAPER, bd=0, highlightthickness=0, width=1, height=1)
        self.tabs = tabs
        self.page = page
        self.prepared = None
        self.transition = self.pending = self.motion = None
        self.water = None
        self.bound_tags = set()
        self.bind('<Configure>', self.schedule)
        self.bind('<Map>', self.on_show)
        self.bind('<Unmap>', self.on_hide)
        self.bind('<Destroy>', self.on_hide)

    @property
    def animated(self):
        return self.winfo_toplevel().animated

    def on_show(self, _event):
        self.cancel_timer('pending')
        if self.prepared != (self.winfo_width(), self.winfo_height()):
            self.draw()
        self.prepared = None
        self.focus_set()
        if self.water and self.animated:
            self.reveal()

    def cancel_timer(self, attribute):
        job = getattr(self, attribute)
        if job:
            self.after_cancel(job)
            setattr(self, attribute, None)

    def on_hide(self, _event=None):
        for name in ('pending', 'transition', 'motion'):
            self.cancel_timer(name)
        if self.water:
            self.water.stop()

    def schedule(self, _event=None):
        self.cancel_timer('pending')
        if self.winfo_ismapped():
            self.pending = self.after_idle(self.draw)

    def switch(self, index):
        if self.tabs.tab(index, 'state') == 'normal' and index != self.tabs.index('current'):
            current = self.tabs.nametowidget(self.tabs.select())
            target = self.tabs.nametowidget(self.tabs.tabs()[index])
            target.prepared = current.winfo_width(), current.winfo_height()
            target.draw(target.prepared)
            self.tabs.select(index)
        return 'break'

    def toggle(self):
        self.winfo_toplevel().animated = not self.animated
        self.draw()

    def poly(self, color, *points, tag='', smooth=False):
        return self.create_polygon(*[round(n * self.s) for n in points], fill=color, tags=tag, smooth=smooth)

    def line(self, color, *points, width=1, tag='', smooth=False):
        return self.create_line(
            *[round(n * self.s) for n in points],
            fill=color,
            width=max(1, round(width * self.s)),
            tags=tag,
            smooth=smooth,
            capstyle='round',
            joinstyle='round',
        )

    def ring(self, x, y, r, color, width=1, fill='', tag=''):
        return self.create_oval(
            *[round(n * self.s) for n in (x - r, y - r, x + r, y + r)],
            outline=color,
            width=max(1, round(width * self.s)),
            fill=fill,
            tags=tag,
        )

    def arc(self, x, y, r, start, extent, color, width, tag=''):
        return self.create_arc(
            *[round(n * self.s) for n in (x - r, y - r, x + r, y + r)],
            start=start,
            extent=extent,
            style='arc',
            outline=color,
            width=max(1, round(width * self.s)),
            tags=tag,
        )

    def text(
        self, x, y, value, size, color=INK, bold=True, latin=False, angle=0, tag='', anchor='w', italic=False
    ):
        font = (
            LATIN if latin else FONT,
            -round(size * self.s),
            'bold' if bold else 'normal',
            'italic' if italic else 'roman',
        )
        return self.create_text(
            round(x * self.s),
            round(y * self.s),
            text=value,
            fill=color,
            font=font,
            anchor=anchor,
            angle=angle,
            tags=tag,
        )

    def star(self, x, y, r, color, tag=''):
        d = 0.23 * r
        self.poly(
            color,
            x,
            y - r,
            x + d,
            y - d,
            x + r,
            y,
            x + d,
            y + d,
            x,
            y + r,
            x - d,
            y + d,
            x - r,
            y,
            x - d,
            y - d,
            tag=tag,
        )

    def place_control(self, widget, x, y, w, h, tag=''):
        self.create_window(
            round(x * self.s),
            round(y * self.s),
            window=widget,
            anchor='nw',
            width=round(w * self.s),
            height=round(h * self.s),
            tags=tag,
        )

    def hot(self, tag, command):
        if tag in self.bound_tags:
            return
        self.bound_tags.add(tag)
        self.tag_bind(tag, '<Button-1>', lambda _: command())

        def hover(active):
            self.configure(cursor='hand2' if active else '')
            self.itemconfigure(tag + '-hover', state='normal' if active else 'hidden')

        self.tag_bind(tag, '<Enter>', lambda _: hover(True))
        self.tag_bind(tag, '<Leave>', lambda _: hover(False))

    def draw(self, size=None):
        self.on_hide()
        width, height = size or (self.winfo_width(), self.winfo_height())
        if min(width, height) < 20:
            return
        self.delete('all')
        self.configure(cursor='')
        self.s = min(width / 1160, height / 720)
        w, h = width / self.s, height / self.s
        extra = (w - 1160) * 0.5
        y = (h - 720) * 0.5
        edge = extra + (323 if self.page else 532)
        self.water = Tide(self, w, h, edge)
        self.header(w, extra)
        self.content(extra, y)

    def header(self, w, extra):
        x = extra + 636
        for i, title in enumerate(('任务主页', '心愿规划')):
            tag = f'tab{i}'
            tx = x + i * 135
            active = i == self.page
            color = BERRY if active else MUTED
            if self.tabs.tab(i, 'state') == 'disabled':
                color = '#b79baa'
            self.poly('', tx - 12, 23, tx + 112, 23, tx + 112, 80, tx - 12, 80, tag=tag)
            self.text(tx + 10, 51, title, 18, color, active, tag=tag)
            if not active:
                self.line('#ffc2da', tx + 12, 71, tx + 82, 71, width=2, tag=(tag, tag + '-hover'))
                self.itemconfigure(tag + '-hover', state='hidden')
                self.hot(tag, lambda n=i: self.switch(n))
        u = x + 135 * self.page
        self.line(BERRY, u + 2, 74, u + 30, 69, u + 83, 71, width=3, tag='ink')
        self.star(u + 91, 70, 6, ROSE, tag='ink')
        if not self.page:
            self.place_control(self.options, extra + 914, 31, 82, 40)
        tx = extra + 1025
        self.poly('', tx - 10, 29, tx + 88, 29, tx + 88, 76, tx - 10, 76, tag='toggle')
        for i, height in enumerate((4, 8, 12, 6, 3)):
            d = height if self.animated else 1
            self.line(
                BERRY if self.animated else MUTED,
                tx + i * 4,
                51 - d,
                tx + i * 4,
                51 + d,
                width=2,
                tag='toggle',
            )
        self.text(tx + 26, 50, '动效开' if self.animated else '动效关', 13, MUTED, False, tag='toggle')
        self.hot('toggle', self.toggle)

    def reveal(self):
        # 指示线和菜单以不同速度滑入。输入框保持在终点，切页后可立即编辑。
        tracks = [('ink', -135 if self.page else 135, 0, 0), ('headline', 29, 8, 0.045)]
        if self.page:
            tracks.append(('dial', -80, 42, 0.015))
        else:
            tracks.extend((f'row{i}', -128, 28, 0.048 * i) for i in range(3))
            tracks.append(('selection', -170, 38, 0.04))
        # 浪头与细线错开滑入，背景变化范围限制在菜单栏内。
        for i, (item, _, _) in enumerate(self.water.rollers):
            tracks.append((item, (65 - i * 5) * (1 if self.page else -1), 0, i * 0.017))
        last = [(0, 0)] * len(tracks)
        started = perf_counter()

        def frame():
            elapsed = perf_counter() - started
            for i, (tag, dx, dy, delay) in enumerate(tracks):
                t = min(1, max(0, (elapsed - delay) / 0.38))
                remaining = (1 - t) ** 3
                x, y = round(dx * remaining * self.s), round(dy * remaining * self.s)
                self.move(tag, x - last[i][0], y - last[i][1])
                last[i] = x, y
            self.transition = self.after(15, frame) if elapsed < 0.49 else None

        frame()

    def content(self, x, y):
        raise NotImplementedError


class Navigation(OceanPage):
    hints = (
        '填写今日心愿，计算达到满奖所需的时间和体力。',
        '对照游戏内的追寻卡选择路线，打开对应的跟跑提示。',
        '将向游戏发送键鼠输入。请检查定位和目标，按 F12 或 End 急停。',
    )
    angles = (27, 84, 147)
    names = ('DAILY WISHES', 'STARLIGHT PURSUIT', 'AUTO COLLECT')
    paths = (('village', '蒂多尼村', '弹床与屋顶'), ('crown', '表达之冠', '滑索与漂浮'), ('city', '万相境彩魇城', '云朵与跳跃'))

    def __init__(self, tabs, modes):
        super().__init__(tabs, 0)
        self.modes = modes
        self.mode = tk.IntVar(self, 0)
        self.trace = tk.BooleanVar(self)
        self.status = tk.StringVar(self, value=self.hints[0])
        self.running = False
        self.goal = ttk.Entry(self)
        self.goal.insert(0, 'stardust=2')
        self.trace_box = ttk.Checkbutton(self, variable=self.trace, text='  录制运动轨迹', cursor='hand2')
        self.readout = Readout(self, self.status, MUTED, FROST)
        self.start = ttk.Button(self, text='开始', style='Action.TButton', cursor='hand2')
        self.cancel = ttk.Button(self, text='停止', state='disabled', style='Cancel.TButton', cursor='hand2')
        self.settings = False
        self.options = ttk.Button(self, text='设置', command=self.toggle_settings, cursor='hand2')
        self.plan = ttk.Button(self, text='进入心愿规划', style='Action.TButton', command=lambda: self.switch(1), cursor='hand2')
        self.guide = ttk.Button(self, text='跟跑手册', style='TButton', cursor='hand2')
        self.pursue = ttk.Button(self, text='执行标定路线', style='Action.TButton', cursor='hand2')
        self.prepare = ttk.Button(self, text='识别路线并预选套装', style='Action.TButton', cursor='hand2')
        self.routes = {key: ttk.Button(self, text=name, style='Guide.TButton', cursor='hand2')
                       for key, name, _ in self.paths}
        self.bind('<Up>', lambda _: self.choose((self.mode.get() - 1) % len(self.modes)))
        self.bind('<Down>', lambda _: self.choose((self.mode.get() + 1) % len(self.modes)))

    def set_running(self, running):
        self.running = running
        state = 'disabled' if running else 'normal'
        for widget in (self.goal, self.trace_box, self.start, self.options, self.guide, self.prepare, self.pursue, self.plan, *self.routes.values()):
            widget.configure(state=state)
        self.tabs.tab(1, state=state)
        self.cancel.configure(state='normal' if running else 'disabled')
        self.schedule()

    def toggle_settings(self):
        if self.running:
            return
        self.settings = not self.settings
        self.options.configure(text='返回' if self.settings else '设置')
        self.status.set('使用两个模拟采集点，不连接游戏。' if self.settings else self.hints[self.mode.get()])
        self.focus_set()
        self.draw()

    def choose(self, index):
        if self.running or (index == self.mode.get() and not self.settings):
            return
        previous = self.selection if self.motion else (self.mode.get(), self.angles[self.mode.get()])
        self.settings = False
        self.options.configure(text='设置')
        self.mode.set(index)
        self.status.set(self.hints[index])
        self.focus_set()
        if not hasattr(self, 'origin'):
            return
        self.draw()
        if self.animated:
            self.slide(previous, index)

    def slide(self, previous, index):
        # 连续按键时从当前波峰位置接续，避免先跳到上个终点。
        position, bearing = previous
        start = perf_counter()
        last_x = last_y = pop = 0

        def frame():
            nonlocal last_x, last_y, pop
            t = min(1, (perf_counter() - start) / 0.4)
            distance = (position - index) * (1 - t) ** 2 * (1 - 1.95 * t)
            # 文字跟随白浪变色，跨过中间选项时也保持对比度。
            for i in range(len(self.modes)):
                delta = i - index - distance
                self.itemconfigure(f'title{i}', fill=BERRY if -0.37 < delta < 0.46 else INK)
                self.itemconfigure(f'caption{i}', fill=DEEP if -0.69 < delta < 0.18 else INK)
            angle = self.angles[index] + (bearing - self.angles[index]) * (1 - t) ** 3 * (1 - 3.5 * t)
            self.selection = (index + distance, angle)
            self.water.rotate(angle)
            x = round(-44 * distance * self.s)
            y = round(115 * distance * self.s)
            self.move('selection', x - last_x, y - last_y)
            last_x, last_y = x, y
            offset = round(23 * self.s * sin(pi * t) * (1 - t) * 2)
            self.move(f'row{index}', offset - pop, 0)
            self.move('headline', pop - offset, 0)
            pop = offset
            self.motion = self.after(15, frame) if t < 1 else None

        frame()

    def menu(self, x, y):
        # 各项沿浪线排列，当前项用白色水波托起。
        active = self.mode.get()
        left = x + 187
        top = y + 247
        u, v = left - 44 * active, top + 115 * active
        tag = ('menu', 'selection')
        self.poly(
            '#ffbdce',
            u - 102,
            v - 14,
            u + 60,
            v - 30,
            u + 407,
            v - 176,
            u + 303,
            v - 44,
            u + 7,
            v + 75,
            u - 81,
            v + 56,
            tag=tag,
            smooth=True,
        )
        self.poly(
            PAPER,
            u - 115,
            v - 42,
            u + 7,
            v - 26,
            u + 353,
            v - 150,
            u + 397,
            v - 154,
            u + 311,
            v - 41,
            u + 54,
            v + 58,
            u - 61,
            v + 57,
            tag=tag,
            smooth=True,
        )
        self.line(ROSE, u - 48, v + 49, u + 74, v + 45, u + 189, v - 1, width=4, smooth=True, tag=tag)
        self.star(u - 39, v + 49, 9, ROSE, tag=tag)
        self.star(u + 266, v - 95, 11, ROSE, tag=tag)
        self.star(u + 286, v - 109, 5, BERRY, tag=tag)
        if self.settings:
            self.delete('selection')
        for i, title in enumerate(self.modes):
            selected = i == active and not self.settings
            tx = left - 44 * i
            ty = top + 115 * i
            tag = ('menu', f'row{i}', f'mode{i}')
            color = BERRY if selected else INK
            # 空白处仍可点击，标签的点击范围不依赖字形。
            self.poly('', tx - 57, ty - 37, tx + 230, ty - 97, tx + 230, ty - 6, tx - 57, ty + 53, tag=tag)
            self.text(
                tx - 42,
                ty + 17,
                f'F{i + 1}',
                18,
                color,
                latin=True,
                angle=12,
                tag=(*tag, f'title{i}'),
                italic=True,
            )
            self.text(tx, ty - 4, title, 50 if selected else 38, color, angle=12, tag=(*tag, f'title{i}'))
            self.text(
                tx + 4,
                ty + 33 if selected else ty + 28,
                self.names[i],
                13,
                DEEP if selected else INK,
                latin=True,
                angle=12,
                italic=True,
                tag=(*tag, f'caption{i}'),
            )
            if not selected and not self.running:
                pointer = f'mode{i}-hover'
                self.star(tx - 60, ty + 21, 8, '#ffeab2', tag=('menu', pointer))
                self.itemconfigure(pointer, state='hidden')
            self.hot(f'mode{i}', lambda n=i: self.choose(n))

    def headline(self, x, y):
        x += 636
        active = self.mode.get()
        self.text(
            x,
            y + 144,
            'SETTINGS   /   OFFLINE' if self.settings else f'0{active + 1}   /   {self.names[active]}',
            15,
            BERRY,
            latin=True,
            italic=True,
            tag='headline',
        )
        self.text(x, y + 194, '离线模拟' if self.settings else self.modes[active], 40, INK, tag='headline')
        self.star(x + 181, y + 180, 11, ROSE, tag='headline')
        self.star(x + 196, y + 169, 5, PETAL, tag='headline')
        if not self.settings and active != 2:
            return
        self.ring(
            x + 370,
            y + 196,
            4,
            PETAL if not self.running else ROSE,
            fill=PETAL if not self.running else ROSE,
            tag='headline',
        )
        self.text(
            x + 385, y + 195, '运行中' if self.running else '等待启动', 14, MUTED, False, tag='headline'
        )

    def content(self, x, y):
        self.origin = x, y
        self.water.compass(x + 285, y + 559)
        self.water.rotate(self.angles[self.mode.get()])
        self.menu(x, y)
        self.line(BERRY, 33, self.water.height - 44, 246, self.water.height - 44, width=36)
        self.text(29, self.water.height - 44, '↑ ↓   切换任务', 14, PAPER)
        self.text(153, self.water.height - 44, 'Ctrl + Tab   切页', 14, PAPER)
        self.headline(x, y)
        x += 636
        self.readout.box.configure(font=(FONT, -max(12, round(15 * self.s))))
        self.place_control(self.readout, x, y + 220, 450, 60)
        if not self.settings and self.mode.get() != 2:
            self.task_details(x, y)
            return
        self.start.configure(text='开始模拟' if self.settings else '开始采集')
        if self.settings:
            self.text(x, y + 333, '模拟目标', 19)
            self.text(x, y + 389, '星光追寻   ×   2', 21, BERRY)
        else:
            self.collection_fields(x, y)
        self.place_control(self.trace_box, x, y + 433, 190, 36)
        self.text(x + 450, y + 451, '仅使用示例数据' if self.settings else 'F12  /  End    实机急停', 14, MUTED, anchor='e')
        # 倾斜的两翼和原生按钮采用同色，保留键盘聚焦和禁用语义。
        fill = OFF if self.running else START
        self.poly(fill, x + 10, y + 511, x + 285, y + 511, x + 270, y + 571, x - 5, y + 571, tag='launch')
        self.place_control(self.start, x + 12, y + 511, 199, 60)
        self.line(
            MUTED if self.running else PAPER,
            x + 214,
            y + 541,
            x + 245,
            y + 541,
            x + 236,
            y + 533,
            width=2,
            tag='launch',
        )
        self.hot('launch', self.start.invoke)
        self.place_control(self.cancel, x + 309, y + 511, 141, 60)

    def collection_fields(self, x, y):
        self.text(x, y + 333, '采集目标', 19)
        self.text(x + 450, y + 333, '多目标用英文逗号分隔', 13, MUTED, False, anchor='e')
        self.poly(BLUSH, x, y + 358, x + 450, y + 358, x + 450, y + 416, x, y + 416)
        self.line('#ff95bf', x, y + 416, x + 450, y + 416, width=2)
        self.ring(x + 27, y + 388, 9, BERRY, 2)
        self.star(x + 27, y + 388, 6, BERRY)
        self.goal.configure(font=(LATIN, -round(18 * self.s), 'bold'))
        self.place_control(self.goal, x + 44, y + 362, 398, 50)

    def task_details(self, x, y):
        daily = self.mode.get() == 0
        rows = (
            ('', '今日心愿', '手动填写或读取截图'),
            ('', '满奖方案', '按耗时规划至 500 分'),
            ('', '体力分配', '预留扫荡与泡泡兑换'),
        ) if daily else self.paths
        self.line('#ffd0df', x + 19, y + 316, x + 19, y + 460, width=2)
        for i, (key, name, detail) in enumerate(rows):
            cy = y + 316 + 72 * i
            self.ring(x + 19, cy, 18, BLUSH, fill=BLUSH)
            self.text(x + 19, cy, f'0{i+1}', 14, BERRY, latin=True, italic=True, anchor='center')
            if daily:
                self.text(x + 57, cy, name, 18)
            else:
                self.place_control(self.routes[key], x + 45, cy - 21, 124, 42)
            self.text(x + 443, cy, detail, 15, MUTED, False, anchor='e')
            if i < 2:
                self.line('#f6e2eb', x + 56, cy + 36, x + 445, cy + 36)
        if not daily:
            self.place_control(self.prepare, x, y + 510, 224, 56)
            self.place_control(self.pursue, x + 236, y + 510, 214, 56)
            self.place_control(self.cancel if self.running else self.guide, x + 320, y + 586, 130, 46)
            self.text(x, y + 610, '选文件后切回游戏  ·  F12 / End 急停', 14, MUTED, False)
            return
        button = self.plan
        self.poly(BERRY, x + 10, y + 522, x + 451, y + 522, x + 436, y + 582, x - 5, y + 582)
        self.place_control(button, x + 12, y + 522, 420, 60)
        self.text(x, y + 624, '仅计算方案，不操作游戏。', 14, MUTED, False)
