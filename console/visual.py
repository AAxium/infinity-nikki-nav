"""星海导航的桌面主题与响应式菜单画布。"""

import sys
import tkinter as tk
from time import perf_counter
from tkinter import ttk

INK = '#301c44'
PINK = '#f53785'
DEEP = '#ba1a63'
PAPER = '#fff8fa'
BLUE = '#b3e1ff'
MUTED = '#6e587c'
FONT = 'Microsoft YaHei UI' if sys.platform == 'win32' else 'Noto Sans CJK SC'
LATIN = 'Arial' if sys.platform == 'win32' else 'DejaVu Sans'


def theme(root):
    style = ttk.Style(root)
    style.theme_use('clam')
    style.layout('TNotebook.Tab', [])
    style.configure('TNotebook', borderwidth=0, tabmargins=0, background=PAPER)
    style.configure('.', font=(FONT, -14), background=PAPER, foreground=INK)
    style.configure('TLabel', background=PAPER)
    style.configure(
        'TButton',
        background=INK,
        foreground='white',
        padding=(10, 7),
        borderwidth=0,
        font=(FONT, -14, 'bold'),
        anchor='center',
    )
    style.map(
        'TButton',
        background=[('disabled', '#e5dae8'), ('pressed', DEEP), ('active', '#683977')],
        foreground=[('disabled', MUTED)],
    )
    style.configure('Action.TButton', background=PINK, font=(FONT, -21, 'bold'))
    style.map(
        'Action.TButton', background=[('disabled', '#e5dae8'), ('pressed', '#a31457'), ('active', DEEP)]
    )
    style.configure(
        'Light.TButton', padding=(2, 4), font=(FONT, -13, 'bold'), background='#ebdff2', foreground=INK
    )
    style.map('Light.TButton', background=[('active', BLUE)])
    for name in ('TEntry', 'TCombobox'):
        style.configure(
            name,
            padding=5,
            fieldbackground='white',
            arrowcolor=INK,
            bordercolor='#d7c4df',
            lightcolor='white',
            darkcolor='white',
            insertcolor=INK,
        )
        style.map(name, bordercolor=[('focus', PINK)], fieldbackground=[('readonly', '#f5edff')])
    style.configure('TCheckbutton', background=PAPER, font=(FONT, -15, 'bold'), indicatorcolor='white')
    style.map('TCheckbutton', indicatorcolor=[('selected', PINK)], background=[('active', PAPER)])
    root.option_add('*Font', (FONT, -14))
    root.option_add('*TCombobox*Listbox.font', (FONT, -14))


class Readout(ttk.Frame):
    """显示可选择、复制的运行消息，内容溢出时显示滚动条。"""

    def __init__(self, parent, variable, color=INK):
        super().__init__(parent)
        self.box = tk.Text(
            self,
            wrap='char',
            bd=0,
            highlightthickness=0,
            bg='#f3eafa',
            fg=color,
            padx=9,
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


class Poster(tk.Canvas):
    """保留原生表单控件，按窗口大小排版标题、星轨和分区。"""

    def __init__(self, tabs, page):
        super().__init__(tabs, background=PAPER, bd=0, highlightthickness=0, width=1, height=1)
        self.tabs = tabs
        self.page = page
        self.prepared = None
        self.transition = None
        self.pending = self.motion = None
        self.bound_tags = set()
        self.bind('<Configure>', self.schedule)
        self.bind('<Map>', self.on_show)
        self.bind('<Unmap>', self.on_hide)

    def on_show(self, event):
        if self.pending:
            self.after_cancel(self.pending)
            self.pending = None
        if self.prepared != (self.winfo_width(), self.winfo_height()):
            self.draw()
        self.prepared = None
        if hasattr(self, 'seam'):
            self.reveal(self.seam, self.winfo_height() / self.s)

    def on_hide(self, event):
        if self.pending:
            self.after_cancel(self.pending)
            self.pending = None
        self.cancel_motion()
        self.cancel_transition()

    def cancel_transition(self):
        if self.transition:
            self.after_cancel(self.transition)
            self.transition = None
        self.delete('wipe')

    def reveal(self, seam, height):
        # 色带在分界线下方滑动，原生输入控件始终可用。
        started = perf_counter()
        for offset, color in [(0, INK), (-47, 'white'), (-65, PINK if self.page else BLUE)]:
            band = self.poly(
                color, -220, 0, seam + 70 + offset, 0, seam - 60 + offset, height, -220, height, tag='wipe'
            )
            self.tag_lower(band, 'edge')
        previous = [0, 0, 0]
        self.move('headline', -120 * self.s, 26 * self.s)
        self.move('subtitle', -190 * self.s, 42 * self.s)

        def frame():
            elapsed = perf_counter() - started
            for i, (tag, delay, dx, dy) in enumerate(
                (('wipe', 0, -seam - 85, 0), ('headline', 0.06, 120, -26), ('subtitle', 0.11, 190, -42))
            ):
                t = min(1, max(0, (elapsed - delay) / 0.31))
                progress = 1 - (1 - t) ** 3
                delta = (progress - previous[i]) * self.s
                self.move(tag, dx * delta, dy * delta)
                previous[i] = progress
            if elapsed < 0.42:
                self.transition = self.after(15, frame)
            else:
                self.transition = None
                self.delete('wipe')

        frame()

    def cancel_motion(self, _event=None):
        if self.motion:
            self.after_cancel(self.motion)
            self.motion = None

    def schedule(self, _event=None):
        if self.pending:
            self.after_cancel(self.pending)
        self.pending = self.after_idle(self.draw)

    def switch(self, index):
        if self.tabs.tab(index, 'state') == 'normal' and index != self.tabs.index('current'):
            current = self.tabs.nametowidget(self.tabs.select())
            target = self.tabs.nametowidget(self.tabs.tabs()[index])
            target.prepared = current.winfo_width(), current.winfo_height()
            target.draw(target.prepared)
            self.tabs.select(index)
        return 'break'

    def poly(self, color, *points, tag=''):
        return self.create_polygon(*[round(n * self.s) for n in points], fill=color, tags=tag)

    def text(self, x, y, value, size, color=INK, bold=True, latin=False, angle=0, tag='', anchor='w'):
        return self.create_text(
            round(x * self.s),
            round(y * self.s),
            text=value,
            fill=color,
            font=(LATIN if latin else FONT, -round(size * self.s), 'bold' if bold else 'normal'),
            anchor=anchor,
            angle=angle,
            tags=tag,
        )

    def star(self, x, y, r, color, tag=''):
        d = 0.22 * r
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

    def place_control(self, widget, x, y, w, h):
        self.create_window(
            round(x * self.s),
            round(y * self.s),
            window=widget,
            anchor='nw',
            width=round(w * self.s),
            height=round(h * self.s),
        )

    def hot(self, tag, command):
        if tag in self.bound_tags:
            return
        self.bound_tags.add(tag)
        self.tag_bind(tag, '<Button-1>', lambda _: command())
        self.tag_bind(tag, '<Enter>', lambda _: self.configure(cursor='hand2'))
        self.tag_bind(tag, '<Leave>', lambda _: self.configure(cursor=''))

    def draw(self, size=None):
        self.pending = None
        width, height = size or (self.winfo_width(), self.winfo_height())
        if min(width, height) < 20:
            return
        self.delete('all')
        self.configure(cursor='')
        self.s = min(width / 1160, height / 720)
        w, h = width / self.s, height / self.s
        # 留出表单最小宽度。超宽窗口的空白由两侧均分。
        x = (w + 1160) / 2 - (702 if self.page else 552)
        y = (h - 720) / 2
        self.seam = seam = x - 50
        self.cancel_transition()
        self.draw_graphics(seam, h)
        # 斜切分界与三色偏移边。
        for offset, color in [(-30, 'white'), (-22, INK), (-5, PINK), (3, PAPER)]:
            a = seam + offset
            self.poly(color, a + 56, 0, w, 0, w, h, a - 72, h, tag='edge')
        self.poly(BLUE, w - 165, 0, w, 0, w, 102)
        self.poly(PINK, w - 86, 0, w, 0, w, 33)
        for i in range(9):
            for j in range(9 - i):
                dx, dy = w - 9 - i * 11, h - 10 - j * 11
                self.poly('#ffc7dc', dx - 2, dy, dx, dy - 2, dx + 2, dy, dx, dy + 2)
        self.star(w - 45, 67, 19, INK)
        self.star(w - 69, 85, 8, PINK)
        self.poly(INK, 0, 0, 254, 0, 225, 45, 0, 56)
        self.star(27, 25, 15, '#ffe38d')
        self.text(51, 25, 'INFINITY  NIKKI', 18, 'white', latin=True, angle=3)
        for i, title in enumerate(('星海导航', '朝夕心愿')):
            tx = x + i * 193
            ty = y + 40
            tag = f'tab{i}'
            active = i == self.page
            if active:
                self.poly(PINK, tx + 7, ty + 9, tx + 198, ty + 2, tx + 174, ty + 58, tx - 9, ty + 62, tag=tag)
            self.poly(
                INK if active else '#eddff0',
                tx + 9,
                ty,
                tx + 192,
                ty - 5,
                tx + 170,
                ty + 48,
                tx - 12,
                ty + 53,
                tag=tag,
            )
            self.text(
                tx + 15,
                ty + 26,
                f'0{i + 1}',
                18,
                '#ff97be' if active else MUTED,
                latin=True,
                angle=2,
                tag=tag,
            )
            self.text(tx + 54, ty + 24, title, 22, 'white' if active else INK, angle=2, tag=tag)
            if not active and self.tabs.tab(i, 'state') != 'disabled':
                self.hot(tag, lambda n=i: self.switch(n))
        self.content(x, y)

    def draw_graphics(self, seam, h):
        main, light, accent = ('#66baff', '#a7e3ff', PINK) if self.page else ('#ff579b', '#ff93be', BLUE)
        self.poly(main, 0, 0, seam + 90, 0, seam + 90, h, 0, h)
        # 星图、轨道和偏移的斜切纸片均用矢量绘制。
        k = min(1.1, (seam - 25) / 520)
        cx, cy = seam * 0.46, h / 2
        self.poly(light, 0, 0, seam + 60, 0, 0, cy + 50)
        self.poly(INK, 0, h - 106, seam + 30, h - 300, seam, h, 0, h)
        self.poly(accent, 0, h - 76, seam, h - 270, 0, h - 49)
        for i in range(15):
            for j in range(15 - i):
                x, y = 9 + 13 * i, 80 + 13 * j
                r = (15 - i - j) * 0.22
                self.poly(main, x - r, y, x, y - r, x + r, y, x, y + r)
        for r, color, width in ((259, 'white', 2), (278, INK, 1), (218, 'white', 5)):
            r *= k
            self.create_oval(
                *[round(n * self.s) for n in (cx - r, cy - r, cx + r, cy + r)],
                outline=color,
                width=max(1, round(width * self.s)),
            )
        self.text(
            seam - 30, cy - 250, f'0{self.page + 1}', 156 * k, 'white', latin=True, angle=11, anchor='e'
        )
        self.star(cx - 117 * k, cy - 211 * k, 49 * k, INK)
        self.star(cx - 119 * k, cy - 215 * k, 40 * k, '#ffe48c')
        self.star(cx - 62 * k, cy - 241 * k, 14 * k, 'white')
        self.star(cx + 132 * k, cy + 170 * k, 83 * k, 'white')
        self.star(cx + 132 * k, cy + 170 * k, 54 * k, accent)
        self.star(cx + 193 * k, cy + 108 * k, 21 * k, INK)
        self.star(cx + 60 * k, cy + 205 * k, 13 * k, '#ffe48c')

        # 两条标题共用局部坐标，在较窄的心愿页等比收紧。
        def strip(color, tag, *coords):
            self.poly(color, *[(cx if i % 2 == 0 else cy) + v * k for i, v in enumerate(coords)], tag=tag)

        first, second, label = (
            ('朝夕', '心愿', 'DAILY  WISHES') if self.page else ('星海', '导航', 'STAR  NAVIGATION')
        )
        strip(INK, 'headline', -310, -92, 174, -183, 114, -27, -310, 57)
        strip(accent, 'headline', -310, -110, 158, -199, 100, -45, -310, 42)
        self.text(cx - 217 * k, cy - 54 * k, first, 119 * k, INK, angle=11, tag='headline')
        strip('white', 'subtitle', -178, 54, 264, -53, 209, 113, -225, 197)
        strip(INK, 'subtitle', -194, 34, 253, -73, 199, 94, -239, 178)
        self.text(cx - 125 * k, cy + 71 * k, second, 122 * k, 'white', angle=12, tag='subtitle')
        self.star(cx + 173 * k, cy + 3 * k, 40 * k, '#ffe48c', tag='subtitle')
        self.text(27, h - 55, label, 24 * k, 'white', latin=True, angle=5)
        self.text(28, h - 23, f'0{self.page + 1}    /    02', 14, accent, latin=True)
        for i in range(2):
            x = 139 + i * 66
            self.poly(
                'white' if self.page == i else '#795485',
                x,
                h - 24,
                x + 58,
                h - 24,
                x + 55,
                h - 18,
                x - 3,
                h - 18,
            )

    def content(self, x, y):
        raise NotImplementedError


class Navigation(Poster):
    hints = (
        '使用两个模拟采集点演练，不连接游戏。默认目标可直接开始。',
        '你来操控角色，程序只提供方向提示。请保持游戏窗口在前台。',
        '将向游戏发送键鼠输入。请确认定位和目标，按 F12 或 End 急停。',
    )

    def __init__(self, tabs, modes):
        super().__init__(tabs, 0)
        self.modes = modes
        self.mode = tk.IntVar(self, 0)
        self.trace = tk.BooleanVar(self)
        self.status = tk.StringVar(self, value=self.hints[0])
        self.running = False
        self.goal = ttk.Entry(self)
        self.goal.insert(0, 'starlight_pursuit=2')
        self.trace_box = ttk.Checkbutton(self, variable=self.trace, text='  录制运动轨迹', cursor='hand2')
        self.readout = Readout(self, self.status)
        self.start = ttk.Button(self, text='开始', style='Action.TButton', cursor='hand2')
        self.cancel = ttk.Button(self, text='停止', state='disabled', cursor='hand2')
        self.guide = ttk.Button(self, text='星光的追寻 · 跟跑手册', style='Light.TButton', cursor='hand2')

    def set_running(self, running):
        self.running = running
        state = 'disabled' if running else 'normal'
        for widget in (self.goal, self.trace_box, self.start, self.guide):
            widget.configure(state=state)
        self.tabs.tab(1, state=state)
        self.cancel.configure(state='normal' if running else 'disabled')
        self.schedule()

    def choose(self, index):
        if self.running or index == self.mode.get():
            return
        self.mode.set(index)
        self.status.set(self.hints[index])
        if not hasattr(self, 'origin'):
            return
        self.draw_modes()
        tag = f'mode{index}'
        # 先向斜上方弹出，再回落到精确选中位置。
        started = perf_counter()
        previous = 0

        def bounce():
            nonlocal previous
            t = min(1, (perf_counter() - started) / 0.23)
            offset = round(28 * (1 - t) ** 2 * (1 - 5 * t) * self.s)
            self.move(tag, (previous - offset) * 0.34, offset - previous)
            previous = offset
            self.motion = self.after(15, bounce) if t < 1 else None

        bounce()

    def draw_modes(self):
        self.cancel_motion()
        self.delete('modes')
        for i, title in enumerate(self.modes):
            active = self.mode.get() == i
            x = self.origin[0] + i * 162
            y = self.origin[1] + 216 - (7 if active else 0)
            tag = f'mode{i}'
            tags = ('modes', tag)
            if active:
                self.poly(INK, x + 10, y + 6, x + 163, y + 6, x + 145, y + 93, x - 8, y + 93, tag=tags)
            self.poly(
                PINK if active else '#ece2f2', x + 8, y, x + 158, y, x + 140, y + 86, x - 10, y + 86, tag=tags
            )
            color = 'white' if active else INK
            cx, cy = x + 75, y + 25
            if i == 0:
                self.poly(color, cx - 13, cy - 12, cx + 12, cy, cx - 13, cy + 12, tag=tags)
            elif i == 1:
                self.poly(color, cx - 15, cy + 2, cx + 13, cy - 13, cx + 1, cy + 14, cx - 3, cy + 4, tag=tags)
            else:
                self.star(cx, cy, 15, color, tag=tags)
                self.star(cx + 13, cy - 8, 6, color, tag=tags)
            self.text(x + 18, y + 17, f'F{i + 1}', 12, color, latin=True, tag=tags)
            self.text(x + 70, y + 59, title, 18, color, tag=tags, anchor='center')
            if not self.running:
                self.hot(tag, lambda n=i: self.choose(n))

    def content(self, x, y):
        self.origin = x, y
        self.text(x, y + 153, '运行模式', 34)
        self.text(x + 159, y + 160, 'M O D E', 14, DEEP, latin=True)
        self.text(x + 478, y + 159, '运行中' if self.running else '等待启动', 14, MUTED, anchor='e')
        self.star(x + 405, y + 159, 8, PINK)
        self.draw_modes()
        self.text(x, y + 345, '采集目标', 22)
        self.text(x + 478, y + 347, '多目标用英文逗号分隔', 14, MUTED, False, anchor='e')
        self.poly(INK, x, y + 375, x + 480, y + 375, x + 480, y + 433, x, y + 433)
        self.poly(PINK, x, y + 375, x + 7, y + 375, x + 7, y + 433, x, y + 433)
        self.goal.configure(font=(LATIN, -round(19 * self.s), 'bold'))
        self.place_control(self.goal, x + 7, y + 377, 471, 54)
        self.place_control(self.trace_box, x, y + 447, 200, 36)
        self.text(x + 478, y + 465, 'F12  /  End   实机急停', 15, DEEP, anchor='e')
        self.readout.box.configure(font=(FONT, -round(14 * self.s)))
        self.place_control(self.readout, x, y + 495, 480, 85)
        self.poly(INK, x + 7, y + 615, x + 186, y + 615, x + 174, y + 683, x - 10, y + 683)
        self.poly(
            '#e5dae8' if self.running else PINK,
            x + 1,
            y + 608,
            x + 180,
            y + 608,
            x + 166,
            y + 676,
            x - 16,
            y + 676,
        )
        self.place_control(self.start, x + 2, y + 610, 160, 64)
        self.place_control(self.cancel, x + 197, y + 615, 83, 53)
        self.place_control(self.guide, x + 292, y + 615, 188, 53)
