"""星海导航的桌面绘制、动效和原生表单。"""

import sys
import tkinter as tk
from math import pi, sin
from time import perf_counter
from tkinter import ttk

from console.glass import FROST
from console.portrait import Portrait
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
    """两页共享顶栏、水面和生命周期。仅让可见且聚焦页面持有动画计时器。"""

    RESIZE_DEBOUNCE_MS = 60

    def __init__(self, tabs, page):
        super().__init__(tabs, background=PAPER, bd=0, highlightthickness=0, width=1, height=1)
        self.tabs = tabs
        self.page = page
        self.prepared = None
        self.transition = self.pending = self.motion = None
        self.water = None
        self.bound_tags = set()
        self._pause_reasons = set()
        self._drawn_size = None
        self._last_resize_draw_ts = None
        self._resize_debounce_ms = self.RESIZE_DEBOUNCE_MS
        self.bind('<Configure>', self.on_configure)
        self.bind('<Map>', self.on_show)
        self.bind('<Unmap>', self.on_hide)
        self.bind('<Destroy>', self._on_destroy)
        self._register_focus_hooks()

    def _register_focus_hooks(self):
        root = self.winfo_toplevel()
        pages = getattr(root, '_ocean_pages', None)
        if pages is None:
            pages = []
            root._ocean_pages = pages
            root._ocean_focused = True

            def _set_focused(focused):
                if root._ocean_focused == focused:
                    return
                root._ocean_focused = focused
                for page in list(pages):
                    if page.winfo_exists():
                        if focused:
                            page.resume_animation('focus')
                        else:
                            page.pause_animation('focus')

            def _on_focus_out(event):
                try:
                    same_root = event.widget.winfo_toplevel() is root
                except (AttributeError, KeyError, tk.TclError):
                    return
                if not same_root:
                    return
                try:
                    focused_widget = root.focus_displayof()
                except KeyError:
                    # 内部 Tk 弹出控件（如 ttk.Combobox 的 popdown）不在 Python 控件树中，
                    # 焦点仍停留在当前应用内，不得按失焦暂停动画。
                    return
                except tk.TclError:
                    return
                # 窗口级失焦（focus_displayof 为空，或显式向 root 派发 FocusOut）暂停动画；
                # 若只是切到同窗口子控件，紧随其后的 <FocusIn> 会立即恢复。
                if event.widget is root or focused_widget is None:
                    _set_focused(False)

            def _on_focus_in(event):
                try:
                    same_root = event.widget.winfo_toplevel() is root
                except (AttributeError, KeyError, tk.TclError):
                    return
                if same_root:
                    _set_focused(True)

            root.bind('<FocusOut>', _on_focus_out, add='+')
            root.bind('<FocusIn>', _on_focus_in, add='+')
            root.bind('<Deactivate>', lambda e: _set_focused(False) if e.widget is root else None, add='+')
            root.bind('<Activate>', lambda e: _set_focused(True) if e.widget is root else None, add='+')
        pages.append(self)
        if not getattr(root, '_ocean_focused', True):
            self._pause_reasons.add('focus')

    def _on_destroy(self, event=None):
        if event is not None and event.widget is not self:
            return
        self.on_hide()
        try:
            root = self.winfo_toplevel()
            pages = getattr(root, '_ocean_pages', None)
            if pages and self in pages:
                pages.remove(self)
        except tk.TclError:
            pass

    @property
    def animated(self):
        return self.winfo_toplevel().animated

    @property
    def animation_paused(self):
        return bool(self._pause_reasons)

    def pause_animation(self, reason='manual'):
        self._pause_reasons.add(reason)
        if self.water:
            self.water.stop()

    def resume_animation(self, reason='manual'):
        self._pause_reasons.discard(reason)
        if (
            not self._pause_reasons
            and self.water
            and self.animated
            and self.winfo_exists()
            and self.winfo_ismapped()
        ):
            self.water.resume()

    def on_show(self, _event):
        self.cancel_timer('pending')
        self._last_resize_draw_ts = None
        if self.prepared != (self.winfo_width(), self.winfo_height()):
            self.draw()
        self.prepared = None
        if self._drawn_size is None:
            self.pending = self.after_idle(self._draw_from_configure)
        self.focus_set()
        if self.water and self.animated and not self.animation_paused:
            self.water.resume()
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

    def _draw_from_configure(self):
        self.pending = None
        self._last_resize_draw_ts = perf_counter()
        self.draw()

    def on_configure(self, event=None):
        if not self.winfo_ismapped():
            return
        if self._drawn_size is None:
            self.cancel_timer('pending')
            self.pending = self.after_idle(self._draw_from_configure)
            return
        width = getattr(event, 'width', None) or self.winfo_width()
        height = getattr(event, 'height', None) or self.winfo_height()
        size = (width, height)
        if min(size) < 20 or size == self._drawn_size:
            return
        self.cancel_timer('pending')
        now = perf_counter()
        if (
            self._last_resize_draw_ts is not None
            and (now - self._last_resize_draw_ts) * 1000.0 < self._resize_debounce_ms
        ):
            self.pending = self.after(self._resize_debounce_ms, self._draw_from_configure)
        else:
            self.pending = self.after_idle(self._draw_from_configure)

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
            target.focus_set()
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

    def place_control(self, widget, x, y, w, h):
        # 复用仍可见的原生控件。重建画布窗口会让按钮在切换时短暂变白。
        tag = f'control-{id(widget)}'
        pos = round(x * self.s), round(y * self.s)
        size = {'width': round(w * self.s), 'height': round(h * self.s)}
        if self.find_withtag(tag):
            self.dtag(tag, 'previous-frame')
            self.coords(tag, *pos)
            self.itemconfigure(tag, **size)
            self.tag_raise(tag)
        else:
            self.create_window(*pos, window=widget, anchor='nw', tags=tag, **size)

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
        self._drawn_size = (width, height)
        self.s = min(width / 1160, height / 720)
        self.addtag_all('previous-frame')
        self.configure(cursor='')
        w, h = width / self.s, height / self.s
        extra = (w - 1160) * 0.5
        y = (h - 720) * 0.5
        edge = extra + (323 if self.page else 532)
        self.water = Tide(self, w, h, edge)
        self.header(w, extra)
        self.content(extra, y)
        self.delete('previous-frame')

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
        # 互相取消正在执行的入场或切换动效，防止争抢同一组画布标签。
        self.cancel_timer('transition')
        self.cancel_timer('motion')
        # 指示线和菜单以不同速度滑入。输入框保持在终点，切页后可立即编辑。
        tracks = [('ink', -135 if self.page else 135, 0, 0), ('headline', 29, 8, 0.045)]
        if self.page:
            tracks.append(('dial', -80, 42, 0.015))
        else:
            tracks.extend((f'row{i}', -95, 18, 0.045 * i) for i in range(3))
            tracks.extend(
                [
                    ('selection', -170, 38, 0.04),
                    ('portrait', -118, 46, 0.02),
                    ('offset-ink', -185, 43, 0),
                    ('profile', 94, -28, 0),
                    ('gleam', -75, 30, 0.065),
                ]
            )
        # 浪头与细线错开滑入，背景变化范围限制在菜单栏内。
        for i, (item, _, _) in enumerate(self.water.rollers):
            tracks.append((item, (65 - i * 5) * (1 if self.page else -1), 0, i * 0.017))
        last = [(0, 0)] * len(tracks)
        started = perf_counter()

        def frame():
            tick_start = perf_counter()
            elapsed = tick_start - started
            for i, (tag, dx, dy, delay) in enumerate(tracks):
                t = min(1, max(0, (elapsed - delay) / 0.38))
                remaining = (1 - t) ** 3
                x, y = round(dx * remaining * self.s), round(dy * remaining * self.s)
                self.move(tag, x - last[i][0], y - last[i][1])
                last[i] = x, y
            frame_ms = (perf_counter() - tick_start) * 1000.0
            next_delay = max(16, round(frame_ms))
            self.transition = self.after(next_delay, frame) if elapsed < 0.49 else None

        frame()

    def content(self, x, y):
        raise NotImplementedError


class Navigation(OceanPage):
    hints = (
        '填写今日心愿，计算达到满奖所需的时间和体力。',
        '心愿洞窟 · 10 / 17 / 13 颗。洞窟跟跑只读计数，从调查零颗开始。',
        '将向游戏发送键鼠输入。按键采集须标定拾取回执才能计数。',
    )
    row_step = (-12, 82)
    names = ('DAILY WISHES', 'STARLIGHT PURSUIT', 'AUTO COLLECT')
    paths = (('cave', '心愿洞窟', '垂绳、小船与大炮'), ('village', '蒂多尼村', '弹床与屋顶'), ('crown', '表达之冠', '滑索与漂浮'))

    def __init__(self, tabs, modes):
        super().__init__(tabs, 0)
        self.art = Portrait(self)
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
        self.calibrate = ttk.Button(self, text="视觉标定中心", command=self.open_calibration, cursor="hand2")
        self.options = ttk.Button(self, text='设置', command=self.toggle_settings, cursor='hand2')
        self.preview = ttk.Button(self, text='地图与回放', command=self.open_preview, cursor='hand2')
        self.plan = ttk.Button(self, text='进入心愿规划', style='Action.TButton', command=lambda: self.switch(1), cursor='hand2')
        self.guide = ttk.Button(self, text='跟跑手册', style='Route.Tool.TButton', cursor='hand2')
        self.pursue = ttk.Button(self, text='执行标定路线', style='Route.Action.TButton', cursor='hand2')
        self.prepare = ttk.Button(self, text='预选能力', style='Route.Action.TButton', cursor='hand2')
        self.record_route = ttk.Button(self, text='只读录制', style='Route.Tool.TButton', cursor='hand2')
        self.sections = ttk.Button(self, text='分段补跑', style='Route.Tool.TButton', cursor='hand2')
        self.trial = ttk.Menubutton(self, text='本地试跑', cursor='hand2')
        self.trial_menu = tk.Menu(self.trial, tearoff=False)
        self.trial.configure(menu=self.trial_menu)
        self.cave = ttk.Button(self, text='洞窟跟跑', style='Route.Tool.TButton', cursor='hand2')
        self.routes = {key: ttk.Button(self, text=name, style='Guide.TButton', cursor='hand2')
                       for key, name, _ in self.paths}
        self.bind('<Up>', lambda _: self.choose((self.mode.get() - 1) % len(self.modes)))
        self.bind('<Down>', lambda _: self.choose((self.mode.get() + 1) % len(self.modes)))

    def set_running(self, running):
        self.running = running
        if running:
            self.pause_animation('running')
        else:
            self.resume_animation('running')
        state = 'disabled' if running else 'normal'
        for widget in (self.goal, self.trace_box, self.start, self.options, self.calibrate, self.preview,
                       self.guide, self.prepare, self.pursue, self.trial, self.record_route,
                       self.sections, self.cave, self.plan, *self.routes.values()):
            widget.configure(state=state)
        self.tabs.tab(1, state=state)
        self.cancel.configure(state='normal' if running else 'disabled')
        self.schedule()

    def open_preview(self):
        if self.settings and not self.running:
            from console.offline_preview import open_preview
            try:
                self.status.set(open_preview())
            except (ValueError, OSError) as exc:
                self.status.set(f'无法生成离线预览 · {exc}')

    def open_calibration(self):
        if self.settings and not self.running:
            from console.calibration import Calibration

            dialog = Calibration(self)
            self.pause_animation('modal')
            dialog.bind(
                '<Destroy>',
                lambda event: self.resume_animation('modal') if event.widget is dialog else None,
                add='+',
            )
            return dialog
        return None

    def activate_mode(self, index):
        """快捷键切换模式：若当前在心愿规划页，先写入目标模式再切回主页，避免双次重绘与动效冲突。"""
        if self.running:
            return 'break'
        if self.tabs.index('current') != 0:
            self.cancel_timer('transition')
            self.cancel_timer('motion')
            self.settings = False
            self.options.configure(text='设置')
            self.mode.set(index)
            self.status.set(self.hints[index])
            self.switch(0)
            return 'break'
        self.choose(index)
        return 'break'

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
        previous = self.selection if self.motion else self.mode.get()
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
        # 互相取消入场过渡与上一次滑入动效，避免并发移动相同画布标签。
        self.cancel_timer('transition')
        self.cancel_timer('motion')
        # 色块沿菜单滑动，套色与人物错开冲入，侧影反向滑动。
        start = perf_counter()
        last = {}

        def shift(tag, dx, dy=0):
            x, y = round(dx * self.s), round(dy * self.s)
            old_x, old_y = last.get(tag, (0, 0))
            self.move(tag, x - old_x, y - old_y)
            last[tag] = x, y

        def frame():
            tick_start = perf_counter()
            t = min(1, (tick_start - start) / 0.46)
            distance = (previous - index) * (1 - t) ** 3 * (1 - 2.4 * t)
            self.selection = index + distance
            dx, dy = self.row_step
            shift('selection', dx * distance, dy * distance)
            pop = 35 * sin(pi * t) * (1 - t) ** 2
            shift(f'row{index}', pop, -pop * 0.17)
            shift('headline', -pop)
            shift('number', pop, -pop)
            cut = (1 - t) ** 3
            shift('profile', 91 * cut, -35 * cut)
            shift('offset-ink', -202 * cut, 43 * cut)
            shift('portrait', -124 * cut + pop * 0.55, 46 * cut)
            shift('gleam', -67 * cut, 18 * cut)
            self.art.sweep(t)
            frame_ms = (perf_counter() - tick_start) * 1000.0
            next_delay = max(16, round(frame_ms))
            self.motion = self.after(next_delay, frame) if t < 1 else None

        frame()

    def menu(self, x, y):
        active = self.mode.get()
        dx, dy = self.row_step
        left, top = x + 117, y + 433
        # 黑色底带与文字分开，选中条在两者之间滑过，点击范围跟随整行。
        for i in range(len(self.modes)):
            tx, ty = left + dx * i, top + dy * i
            self.poly(
                '#341a2f',
                tx - 79,
                ty - 18,
                tx + 211,
                ty - 70,
                tx + 185,
                ty + 6,
                tx - 68,
                ty + 50,
                tag=('menu', f'row{i}'),
            )
        if not self.settings:
            u, v = left + dx * active, top + dy * active
            tag = ('menu', 'selection')
            self.poly(PAPER, u - 98, v - 10, u + 275, v - 78, u + 233, v - 1, u - 86, v + 60, tag=tag)
            self.poly('#ed1966', u - 94, v - 23, u + 249, v - 77, u + 220, v - 1, u - 69, v + 52, tag=tag)
            self.poly('#ff5891', u - 75, v + 51, u + 194, v + 2, u + 45, v + 39, tag=tag)
            self.poly(INK, u + 215, v - 66, u + 268, v - 79, u + 251, v - 68, tag=tag)
            self.star(u + 216, v - 44, 16, PAPER, tag=tag)
            self.star(u + 238, v - 56, 6, PAPER, tag=tag)
        for i, title in enumerate(self.modes):
            selected = i == active and not self.settings
            tx, ty = left + dx * i, top + dy * i
            tag = ('menu', f'row{i}', f'mode{i}')
            self.poly('', tx - 77, ty - 19, tx + 205, ty - 68, tx + 191, ty + 5, tx - 69, ty + 50, tag=tag)
            if selected:
                tx += 14
                ty -= 2
            self.text(
                tx - 54,
                ty + 11,
                f'F{i + 1}',
                17,
                PAPER if selected else '#ff94ba',
                latin=True,
                angle=10,
                italic=True,
                tag=tag,
            )
            self.text(tx - 9, ty - 7, title, 42 if selected else 33, PAPER, angle=10, tag=tag)
            self.text(
                tx - 6,
                ty + 26 if selected else ty + 22,
                self.names[i],
                12,
                PAPER if selected else '#ffb3ce',
                latin=True,
                angle=10,
                italic=True,
                tag=tag,
            )
            if not selected and not self.running:
                pointer = f'mode{i}-hover'
                self.star(tx + 163, ty - 26, 10, '#ffeab2', tag=(*tag, pointer))
                self.itemconfigure(pointer, state='hidden')
            self.hot(f'mode{i}', lambda n=i: self.choose(n))

    def headline(self, x, y):
        x += 636
        active = self.mode.get()
        tag = 'headline'
        self.poly('#ffdfec', x - 8, y + 204, x + 220, y + 182, x + 160, y + 209, x - 14, y + 216, tag=tag)
        self.poly(BERRY, x, y + 128, x + 8, y + 128, x + 3, y + 144, x - 5, y + 144, tag=tag)
        self.text(
            x + 15,
            y + 135,
            'SETTINGS   /   OFFLINE' if self.settings else self.names[active],
            15,
            BERRY,
            latin=True,
            italic=True,
            tag=tag,
        )
        self.text(x - 2, y + 183, '离线模拟' if self.settings else self.modes[active], 43, INK, tag=tag)
        self.star(x + 200, y + 164, 12, ROSE, tag=tag)
        self.star(x + 214, y + 152, 5, PETAL, tag=tag)
        if not self.settings:
            self.text(
                x + 449,
                y + 152,
                f'0{active + 1}',
                85,
                '#ffd8e9',
                latin=True,
                italic=True,
                anchor='e',
                tag='number',
            )
            self.line('#fd91bb', x + 314, y + 185, x + 454, y + 121, width=2, tag='number')
            self.star(x + 447, y + 124, 10, ROSE, tag='number')
        if not self.settings and active != 2:
            return
        self.ring(
            x + 370,
            y + 204,
            4,
            PETAL if not self.running else ROSE,
            fill=PETAL if not self.running else ROSE,
            tag='headline',
        )
        self.text(
            x + 385, y + 203, '运行中' if self.running else '等待启动', 14, MUTED, False, tag='headline'
        )

    def content(self, x, y):
        self.origin = x, y
        self.art.draw(x, y, self.mode.get())
        self.water.brand()
        self.menu(x, y)
        self.text(x + 29, y + 684, '↑ ↓   切换任务', 14, PAPER)
        self.text(x + 153, y + 684, 'Ctrl + Tab   切页', 14, PAPER)
        self.headline(x, y)
        x += 636
        self.readout.box.configure(font=(FONT, -max(12, round(15 * self.s))))
        self.place_control(self.readout, x, y + 220, 450, 60)
        if not self.settings and self.mode.get() != 2:
            self.task_details(x, y)
            return
        self.start.configure(text='开始模拟' if self.settings else '开始采集')
        if self.settings:
            self.place_control(self.preview, x + 240, y + 296, 210, 50)
            self.place_control(self.calibrate, x + 240, y + 360, 210, 50)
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
            ttk.Style(self).configure('Route.Action.TButton', width=0, padding=(5, 5),
                                      font=(FONT, -max(14, round(18 * self.s)), 'bold'))
            ttk.Style(self).configure('Route.Tool.TButton', width=0, padding=(3, 4),
                                      font=(FONT, -max(13, round(16 * self.s))))
            self.place_control(self.prepare, x, y + 510, 126, 56)
            self.place_control(self.pursue, x + 138, y + 510, 164, 56)
            self.place_control(self.trial, x + 314, y + 510, 136, 56)
            if self.running:
                self.place_control(self.cancel, x + 320, y + 586, 130, 46)
                self.text(x, y + 610, '5 秒内切回游戏  ·  F12 / End 急停', 14, MUTED, False)
            else:
                self.place_control(self.record_route, x, y + 586, 102, 46)
                self.place_control(self.sections, x + 110, y + 586, 102, 46)
                self.place_control(self.cave, x + 220, y + 586, 120, 46)
                self.place_control(self.guide, x + 348, y + 586, 102, 46)
            return
        button = self.plan
        self.poly(BERRY, x + 10, y + 522, x + 451, y + 522, x + 436, y + 582, x - 5, y + 582)
        self.place_control(button, x + 12, y + 522, 420, 60)
        self.text(x, y + 624, '仅计算方案，不操作游戏。', 14, MUTED, False)
