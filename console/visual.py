"""星海导航的桌面绘制、动效和原生表单。"""

import sys
import tkinter as tk
from math import pi, sin
from time import perf_counter
from tkinter import ttk

from console.glass import FROST
from console.tide import BERRY, BLUSH, INK, MUTED, PAPER, PETAL, ROSE, Tide
from tasks.pursuit import KNOWLEDGE

FONT = 'Microsoft YaHei UI' if sys.platform == 'win32' else 'Noto Sans CJK SC'
LATIN = 'Arial' if sys.platform == 'win32' else 'DejaVu Sans'
DEEP = '#982757'
OFF = '#f4e6ec'
START = BERRY
STOP = '#8e1840'
TEAL = '#17695e'
CAUTION = '#923d19'
RULE = '#ecdde6'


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
    for name in ('Target.TCombobox', 'Target.TSpinbox', 'Target.TEntry'):
        style.configure(name, padding=6, fieldbackground=PAPER, background=PAPER,
                        bordercolor='#cd9ab3', lightcolor=PAPER, darkcolor=PAPER, arrowcolor=DEEP)
        style.map(name, bordercolor=[('focus', BERRY)], fieldbackground=[('readonly', PAPER)],
                  selectbackground=[('readonly', PAPER)], selectforeground=[('readonly', INK)])
    for name, background, foreground, hover in (
        ('Main.TButton', BERRY, PAPER, '#ac2059'),
        ('Soft.TButton', '#fbe6f0', DEEP, '#f9d4e5'),
        ('Warn.TButton', '#ffecdf', CAUTION, '#ffddc6'),
        ('Warn.TMenubutton', '#ffecdf', CAUTION, '#ffddc6'),
    ):
        style.configure(name, background=background, foreground=foreground, width=0,
                        padding=(6, 4), borderwidth=0, anchor='center', arrowcolor=foreground)
        style.map(name, background=[('disabled', OFF), ('pressed', DEEP), ('active', hover)],
                  foreground=[('disabled', MUTED), ('pressed', PAPER)])
    style.configure('Choice.Toolbutton', anchor='center', borderwidth=0, padding=3, width=0)
    style.map('Choice.Toolbutton',
              background=[('disabled', OFF), ('selected', PAPER), ('active', '#fff5fa'), ('!selected', '#f5e7ee')],
              foreground=[('disabled', MUTED), ('selected', DEEP), ('!selected', MUTED)])
    root.option_add('*Font', (FONT, -14))
    root.option_add('*TCombobox*Listbox.font', (FONT, -14))


class Readout(ttk.Frame):
    """显示可选择、复制的运行消息，内容溢出时显示滚动条。"""

    def __init__(self, parent, variable, color=INK, background=BLUSH, *, fold_details=False):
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

        def toggle_details():
            self.show_details = not self.show_details
            update_text()

        self.show_details = False
        if fold_details:
            self.details = ttk.Button(self, text='运行详情', style='Soft.TButton',
                                      command=toggle_details, cursor='hand2')

        def update_text(*_):
            text = variable.get()
            if fold_details:
                summary, _, details = text.partition('\n\n')
                if details:
                    if not self.details.winfo_manager():
                        self.details.pack(side='right', padx=(10, 0), anchor='n', before=self.box)
                    self.details.configure(text='返回摘要' if self.show_details else '运行详情')
                    text = details if self.show_details else summary
                else:
                    self.show_details = False
                    self.details.pack_forget()
            self.box.configure(state='normal')
            self.box.delete('1.0', 'end')
            self.box.insert('1.0', text)
            self.box.configure(state='disabled')
            self.box.yview_moveto(0)

        self.box.configure(yscrollcommand=scroll)
        self.refresh = update_text
        variable.trace_add('write', update_text)
        update_text()

    def show_summary(self):
        if self.show_details:
            self.show_details = False
            self.refresh()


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

    def rounded(self, x, y, w, h, color, radius=14, *, border='', tag=''):
        r = min(radius, w / 2, h / 2)
        a, b = x + w, y + h
        item = self.poly(color, x+r, y, a-r, y, a, y, a, y+r, a, b-r, a, b, a-r, b,
                         x+r, b, x, b, x, b-r, x, y+r, x, y, x+r, y, smooth=True, tag=tag)
        if border:
            self.itemconfigure(item, outline=border)
        return item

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
            if getattr(self, 'running', False) and tag != 'toggle':
                active = False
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
        edge = extra + 323
        self.water = Tide(self, w, h, edge)
        self.header(w, extra)
        self.content(extra, y)
        self.delete('previous-frame')

    def header(self, w, extra):
        x = extra + 397
        for i, title in enumerate(('任务主页', '心愿表单')):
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
            self.place_control(self.options, extra + 865, 32, 122, 38)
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
            tracks.append(('selection', -30, 0, 0.04))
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
    """任务入口。默认展示手动追寻，自动操作需要另选，启动后只保留停止入口。"""

    hints = (
        '试用示例不会覆盖草稿。打开表单后，可点击“返回草稿”继续填写。',
        '实时跟跑仅支持心愿洞窟。三段分别收集 10、17、13 颗，按 F12 或 End 停止。',
        '将向游戏发送键鼠输入。按键拾取需要标定回执，才能确认采集数量。',
    )
    row_step = (0, 102)
    descriptions = ('规划满奖与体力分配', '查看攻略与跟跑提示', '按目标领航或采集')
    activities = {
        'prepare': '预选能力', 'route': '执行标定路线', 'sections': '分段补跑',
        'trial': '本地短段试跑', 'ridge': '落石谷连跑', 'cave': '心愿洞窟跟跑',
        'record': '录制路线', 'collect': '自动采集', 'assist': '只读领航', 'demo': '离线模拟',
    }

    def __init__(self, tabs, modes, *, assist_mode=False, list_materials=None):
        super().__init__(tabs, 0)
        self.modes = modes
        self.mode = tk.IntVar(self, 2 if assist_mode else 0)
        self.assist_mode = tk.BooleanVar(self, assist_mode)
        self.auto_pursuit = tk.BooleanVar(self, False)
        self.trace = tk.BooleanVar(self)
        self.list_materials = list_materials
        self.running = self.settings = False
        self.activity = None
        self.status = tk.StringVar(self, value=self.hint())
        self.readout = Readout(self, self.status, MUTED, FROST, fold_details=True)
        self.multiple = tk.BooleanVar(self, False)
        self.batch_toggle = ttk.Checkbutton(self, text='  批量填写', cursor='hand2',
                                            variable=self.multiple, command=self.choice_changed)
        self.goal = ttk.Entry(self, style='Target.TEntry')
        self.material = ttk.Combobox(self, style='Target.TCombobox', postcommand=self.refresh_materials)
        self.quantity = ttk.Spinbox(self, from_=1, to=99999, increment=1, style='Target.TSpinbox')
        self.quantity.set('2')
        self.material_names = {
            False: tk.StringVar(self, 'stardust'),
            True: tk.StringVar(self, 'starlight_pursuit'),
        }
        self.material.configure(textvariable=self.material_names[assist_mode])
        if assist_mode:
            self.refresh_materials()
        self.trace_box = ttk.Checkbutton(self, variable=self.trace, text='  保存运动轨迹', cursor='hand2')

        def button(label, style='Soft', command=None):
            return ttk.Button(self, text=label, command=command, style=style + '.TButton', cursor='hand2')

        def choices(variable, labels):
            return tuple(ttk.Radiobutton(self, text=label, variable=variable, value=bool(i),
                                         style='Choice.Toolbutton', cursor='hand2')
                         for i, label in enumerate(labels))

        self.start = button('开始采集', 'Main')
        self.cancel = button('停止', 'Cancel')
        self.cancel.configure(state='disabled')
        self.calibrate = button('视觉标定中心', command=self.open_calibration)
        self.options = button('离线工具', command=self.toggle_settings)
        self.preview = button('地图与回放', command=self.open_preview)
        self.plan = button('填写今日心愿', 'Main', self.open_wishes)
        self.example = button('试用示例', command=lambda: self.open_wishes(example=True))
        self.guide = button('查看分区攻略', 'Main')
        self.area = ttk.Combobox(self, values=list(KNOWLEDGE['routes']), state='readonly', height=12)
        self.area.set('心愿洞窟')
        self.area.bind('<<ComboboxSelected>>', self.update_guide)
        self.record_route = button('只读录制')
        self.cave = button('开始跟跑')
        self.prepare = button('预选能力', 'Warn')
        self.pursue = button('执行标定路线', 'Warn')
        self.sections = button('分段补跑', 'Warn')
        self.trial = ttk.Menubutton(self, text='本地试跑', style='Warn.TMenubutton', cursor='hand2')
        self.trial_menu = tk.Menu(self.trial, tearoff=False)
        self.trial.configure(menu=self.trial_menu)
        self.pursuit_choices = choices(self.auto_pursuit, ('攻略与跟跑', '自动操作'))
        self.collection_choices = choices(self.assist_mode, ('自动采集', '只读领航'))
        self.assist_mode.trace_add('write', self.choice_changed)
        self.auto_pursuit.trace_add('write', self.choice_changed)
        self.bind('<Up>', lambda _: self.choose((self.mode.get() - 1) % len(self.modes)))
        self.bind('<Down>', lambda _: self.choose((self.mode.get() + 1) % len(self.modes)))

    def hint(self):
        mode = self.mode.get()
        if self.settings:
            return '模拟使用两个示例采集点。勾选“保存运动轨迹”后，可在地图与回放中导入查看。'
        if mode == 1 and self.auto_pursuit.get():
            return '自动操作会发送键鼠输入。启动后 5 秒内切回游戏，按 F12 或 End 急停。'
        if mode == 1:
            from tasks.pursuit_cave import TEMPLATES
            if not TEMPLATES.is_file():
                return '本机缺少洞窟计数模板，可以先查看攻略。跟跑前请按 docs/visual_flow.md 中的“心愿洞窟跟跑”准备模板。'
        if mode == 2 and self.assist_mode.get():
            return '只读领航不发按键。选择 starlight_pursuit 可使用星光追寻点位，自行移动与拾取。'
        return self.hints[mode]

    def refresh_materials(self):
        if self.list_materials:
            self.material.configure(values=self.list_materials())

    def goal_spec(self):
        if self.multiple.get():
            return self.goal.get().strip()
        name, count = self.material.get().strip(), self.quantity.get().strip()
        if not name or any(separator in name for separator in (',', '=', '，')):
            raise ValueError('请选择或填写一种材料编号。输入多种材料时请先勾选“批量填写”。')
        if not count.isdecimal() or int(count) < 1:
            raise ValueError('请在数量栏填写大于 0 的整数。')
        return f'{name}={count}'

    def choice_changed(self, name=None, *_):
        if self.running or self.settings or self.mode.get() == 0:
            return
        if name == str(self.auto_pursuit) and self.mode.get() != 1:
            return
        if self.mode.get() == 2:
            self.material.configure(textvariable=self.material_names[self.assist_mode.get()])
        self.status.set(self.hint())
        self.draw()

    def set_running(self, running, activity=None):
        self.running = running
        self.activity = activity if running else None
        if running:
            self.pause_animation('running')
        else:
            self.resume_animation('running')
        state = 'disabled' if running else 'normal'
        for widget in (self.goal, self.material, self.quantity, self.batch_toggle, self.trace_box,
                       self.start, self.options, self.calibrate, self.preview,
                       self.guide, self.prepare, self.pursue, self.trial, self.record_route, self.sections,
                       self.cave, self.plan, self.example, *self.pursuit_choices, *self.collection_choices):
            widget.configure(state=state)
        self.area.configure(state='disabled' if running else 'readonly')
        self.tabs.tab(1, state=state)
        self.cancel.configure(state='normal' if running else 'disabled')
        self.schedule()

    def open_wishes(self, *, example=False):
        if self.running or self.settings or self.mode.get() != 0:
            return
        form = self.tabs.nametowidget(self.tabs.tabs()[1])
        form.show_example(example)
        self.switch(1)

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

    def select_task(self, index):
        if index == 1 and self.mode.get() != 1 and self.auto_pursuit.get():
            self.auto_pursuit.set(False)
        self.settings = False
        self.options.configure(text='离线工具')
        self.mode.set(index)
        if index == 2:
            self.refresh_materials()
        self.status.set(self.hint())

    def activate_mode(self, index):
        """从心愿表切换时先更新任务，避免重复绘制。"""
        if self.running:
            return 'break'
        if self.tabs.index('current') != 0:
            self.select_task(index)
            self.switch(0)
        else:
            self.choose(index)
        return 'break'

    def toggle_settings(self):
        if self.running:
            return
        self.settings = not self.settings
        self.options.configure(text='返回任务' if self.settings else '离线工具')
        self.status.set(self.hint())
        self.focus_set()
        self.draw()

    def choose(self, index):
        if self.running or (index == self.mode.get() and not self.settings):
            return
        previous = self.selection if self.motion else self.mode.get()
        self.select_task(index)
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
            shift('headline', -pop)
            frame_ms = (perf_counter() - tick_start) * 1000.0
            next_delay = max(16, round(frame_ms))
            self.motion = self.after(next_delay, frame) if t < 1 else None

        frame()

    def nav_symbol(self, index, x, y, color, tag):
        if index == 0:
            self.rounded(x - 13, y - 11, 26, 24, '', 5, border=color, tag=tag)
            self.line(color, x - 12, y - 4, x + 12, y - 4, width=2, tag=tag)
            for dx in (-7, 7):
                self.line(color, x + dx, y - 14, x + dx, y - 8, width=2, tag=tag)
            self.line(color, x - 5, y + 4, x - 1, y + 8, x + 6, y + 1, width=2, tag=tag)
        elif index == 1:
            self.line(color, x - 9, y + 12, x + 12, y + 6, x - 16, y - 4, x + 5, y - 10,
                      width=2, smooth=True, tag=tag)
            self.ring(x - 10, y + 12, 3, color, fill=color, tag=tag)
            self.star(x + 7, y - 10, 9, color, tag=tag)
        else:
            self.line(color, x - 13, y - 2, x - 9, y + 12, x + 9, y + 12, x + 13, y - 2, width=2, tag=tag)
            self.line(color, x - 15, y - 2, x + 15, y - 2, width=2, tag=tag)
            for side in (-1, 1):
                self.line(color, x + 9 * side, y - 3, x + 3 * side, y - 12, width=2, tag=tag)
                self.line(color, x + 4 * side, y + 3, x + 4 * side, y + 7, width=2, tag=tag)

    def menu(self, x, y):
        active = self.mode.get()
        left, top = x + 34, y + 217
        step = self.row_step[1]
        self.text(left + 11, top - 35, '选择任务' if not self.running else '运行时已锁定任务', 16, INK)
        for i in range(len(self.modes)):
            selected = i == active and not self.settings
            self.rounded(left, top + step * i, 298, 86, BERRY if selected else '#fff6fa',
                         18, border=PAPER, tag=('menu', f'row{i}'))
        if not self.settings:
            # 只滑动侧边指示条，文字与底色同时更新，点击区域始终留在原位。
            self.rounded(left - 11, top + step * active + 20, 5, 46, BERRY, 3, tag=('menu', 'selection'))
        for i, title in enumerate(self.modes):
            selected = i == active and not self.settings
            tag = ('menu', f'row{i}', f'mode{i}')
            cy = top + step*i + 43
            color = PAPER if selected else INK
            accent = PAPER if selected else DEEP
            # 整行的点击区域不随文字宽度或选中状态改变。
            self.rounded(left, cy - 43, 298, 86, '', 18, tag=tag)
            self.nav_symbol(i, left + 36, cy, accent, tag)
            self.text(left + 68, cy - 13, title, 22, color, tag=tag)
            self.text(left + 68, cy + 16, self.descriptions[i], 15, PAPER if selected else MUTED, False, tag=tag)
            self.rounded(left + 237, cy - 14, 42, 28, '#a71f53' if selected else '#f9e3ee', 8, tag=tag)
            self.text(left + 258, cy, f'F{i + 1}', 15, accent, latin=True, anchor='center', tag=tag)
            if not selected and not self.running:
                pointer = f'mode{i}-hover'
                self.rounded(left + 2, cy - 41, 294, 82, '', 17, border=ROSE, tag=(*tag, pointer))
                self.itemconfigure(pointer, state='hidden')
            self.hot(f'mode{i}', lambda n=i: self.choose(n))

    def shortcuts(self):
        x, y = self.origin[0] + 34, self.water.height - 66
        tag = 'shortcuts'
        self.rounded(x, y, 298, 40, '#fff6fa', 15, tag=tag)
        if self.running:
            self.text(x + 149, y + 20, '停止后可切换任务', 14, MUTED, anchor='center', tag=tag)
            return
        self.text(x + 19, y + 20, '↑ ↓   切换任务', 14, MUTED, tag=tag)
        self.line('#dbb5c7', x + 139, y + 13, x + 139, y + 27, tag=tag)
        self.text(x + 158, y + 20, 'Ctrl + Tab   切页', 14, MUTED, tag=tag)

    def headline(self, x, y, title, badge, *, live=False):
        self.text(x, y + 138, title, 33, tag='headline')
        fg, bg = (CAUTION, '#ffebdc') if live else (TEAL, '#e1f5ed')
        width = 44 + 15 * len(badge)
        bx = x + 680 - width
        self.rounded(bx, y + 120, width, 36, bg, 18, tag='badge')
        self.ring(bx + 19, y + 138, 4, fg, fill=fg, tag='badge')
        self.text(bx + 32, y + 138, badge, 15, fg, tag='badge')

    def mode_bar(self, x, y, controls, selected, description):
        self.rounded(x, y + 180, 296, 48, '#f5e7ee', 10)
        for i, button in enumerate(controls):
            self.place_control(button, x + 4 + i*145, y + 184, 143, 40)
        left = x + 48 + int(selected)*145
        self.line(BERRY, left, y + 225, left + 56, y + 225, width=3)
        self.text(x + 317, y + 204, description, 15, MUTED, False)

    def action_row(self, x, cy, title, detail, button, *, rule=True):
        self.text(x + 4, cy - 13, title, 18)
        self.text(x + 4, cy + 15, detail, 15, MUTED, False)
        self.place_control(button, x + 500, cy - 22, 180, 44)
        if rule:
            self.line(RULE, x, cy + 42, x + 680, cy + 42)

    def content(self, x, y):
        self.origin = x, y
        scale = self.s
        style = ttk.Style(self)
        for name, size in (('Soft.TButton', 16), ('Main.TButton', 18), ('Warn.TButton', 16),
                           ('Warn.TMenubutton', 16), ('Choice.Toolbutton', 16), ('Cancel.TButton', 18)):
            style.configure(name, font=(FONT, -max(13, round(size * scale)), 'bold'))
        self.readout.box.configure(font=(FONT, -max(12, round(15 * scale))))
        self.menu(x, y)
        self.shortcuts()
        x += 408
        if self.running:
            self.running_panel(x, y)
            return
        if self.settings:
            self.tool_panel(x, y)
        elif self.mode.get() == 0:
            self.wish_panel(x, y)
        elif self.mode.get() == 1:
            self.pursuit_panel(x, y)
        else:
            self.collection_fields(x, y)
        self.line(RULE, x, y + 589, x + 680, y + 589)
        self.ring(x + 13, y + 619, 10, DEEP, 1.5)
        self.text(x + 13, y + 619, 'i', 15, DEEP, latin=True, anchor='center')
        self.place_control(self.readout, x + 36, y + 603, 644, 72)

    def wish_panel(self, x, y):
        self.headline(x, y, '规划今日心愿', '仅计算方案')
        self.rounded(x, y + 184, 680, 140, '#fcebf3', 22)
        self.text(x + 25, y + 226, '今天做哪几项最快拿满奖励？', 21)
        self.text(x + 25, y + 266, '根据你的积分、体力和六项心愿，找出最省时的组合。', 16, MUTED, False)
        self.ring(x + 596, y + 254, 53, PAPER, 4, fill=PAPER)
        self.arc(x + 596, y + 254, 53, 90, 293, BERRY, 4)
        self.star(x + 596, y + 201, 9, BERRY)
        self.text(x + 596, y + 244, '500', 30, BERRY, latin=True, anchor='center')
        self.text(x + 596, y + 273, '满奖积分', 14, DEEP, anchor='center')
        for i, (title, detail) in enumerate((
            ('填写心愿表', '填入当前积分和体力，录入六项心愿。也可以导入存档。'),
            ('计算满奖方案', '点击计算，查看推荐顺序、预计用时和体力分配。'),
        )):
            cy = y + 376 + i*70
            self.ring(x + 21, cy, 17, '#fbe6f0', fill='#fbe6f0')
            self.text(x + 21, cy, str(i + 1), 17, BERRY, latin=True, anchor='center')
            self.text(x + 54, cy, title, 18)
            self.text(x + 188, cy, detail, 15, MUTED, False)
        self.place_control(self.plan, x, y + 509, 235, 54)
        self.place_control(self.example, x + 250, y + 509, 158, 54)
        self.text(x + 680, y + 536, '不会自动扫荡或兑换。', 15, MUTED, False, anchor='e')

    def pursuit_panel(self, x, y):
        auto = self.auto_pursuit.get()
        self.headline(x, y, '星光的追寻', '会控制游戏' if auto else '不控制游戏', live=auto)
        description = '仅限已标定的路线，目前未验证全程自动跑图。' if auto else '自己跑图，按手册或实时提示收集结晶。'
        self.mode_bar(x, y, self.pursuit_choices, auto, description)
        if auto:
            rows = (
                ('只切换能力', '选择追寻卡配置，按已装备的能力图标核对。', self.prepare),
                ('从追寻卡出发', '选择含移动和拾取步骤的实机配置文件。', self.pursue),
                ('从挑战内补跑', '停在已标定的起点，选择分段配置文件。', self.sections),
                ('试跑已标定短段', '仅支持落石谷和蒂多尼村，选择后会自动移动。', self.trial),
            )
            for i, (title, detail, button) in enumerate(rows):
                self.action_row(x, y + 282 + i*85, title, detail, button, rule=i < len(rows) - 1)
            return
        self.rounded(x, y + 250, 680, 143, '#fcebf3', 18)
        self.text(x + 21, y + 281, '路线手册', 20)
        self.text(x + 128, y + 282, f'共 {len(KNOWLEDGE["routes"])} 个分区，查看结晶点位和移动步骤。', 15, MUTED, False)
        self.area.configure(font=(FONT, -max(13, round(17 * self.s))), style='Target.TCombobox')
        self.place_control(self.area, x + 21, y + 306, 229, 48)
        self.place_control(self.guide, x + 479, y + 306, 180, 48)
        self.text(x + 270, y + 330, self.guide_summary(), 15, DEEP, tag='guide-summary')
        self.text(x + 21, y + 373, '只在浏览器打开攻略，不会切换游戏中的分区。', 14, MUTED, False)
        self.action_row(x, y + 445, '心愿洞窟跟跑', '先进入调查并停在 0/40。开始后 5 秒内切回游戏。', self.cave)
        self.action_row(x, y + 533, '录制自己的路线', '手动跑图，将游戏画面保存到本机，供回看与标定。', self.record_route, rule=False)

    def guide_summary(self):
        route = KNOWLEDGE['routes'][self.area.get()]
        groups = route['replay']['groups']
        last = groups[-1]['last'] if groups else 0
        return f'攻略记录 {last}/40 颗'

    def update_guide(self, _event):
        self.itemconfigure('guide-summary', text=self.guide_summary())
        route = KNOWLEDGE['routes'][self.area.get()]
        skills = '、'.join(route['abilities'])
        parts = [self.area.get(), route['area']]
        if skills:
            parts.append('路线能力参考  ' + skills)
        if route['replay']['groups'][-1]['last'] < 40:
            parts.append('攻略未记录到满数')
        self.status.set(' · '.join(parts) + '。实时跟跑仅支持心愿洞窟。')

    def collection_fields(self, x, y):
        assist = self.assist_mode.get()
        self.headline(x, y, '资源采集', '只读画面' if assist else '会控制游戏', live=not assist)
        self.mode_bar(x, y, self.collection_choices, assist,
                      '由你移动和拾取，程序只提供方向提示。' if assist else '程序会移动角色，并尝试拾取目标资源。')
        field_font = (FONT, -max(14, round(17 * self.s)))
        self.place_control(self.batch_toggle, x + 551, y + 259, 129, 36)
        if self.multiple.get():
            self.text(x, y + 277, '材料编号=数量，多种材料用英文逗号分隔', 17)
            self.goal.configure(font=field_font)
            self.place_control(self.goal, x, y + 305, 680, 50)
            caption = '例如  stardust=2,starlight_crystal=5'
        else:
            self.text(x, y + 277, '材料编号', 18)
            self.text(x + 449, y + 277, '数量', 18)
            self.material.configure(font=field_font)
            self.quantity.configure(font=field_font)
            self.place_control(self.material, x, y + 305, 428, 50)
            self.place_control(self.quantity, x + 449, y + 305, 231, 50)
            values = self.material['values']
            if not values:
                caption = '未找到本机材料，请先导入采集点，或在离线工具中模拟。'
            elif not assist and tuple(values) == ('starlight_pursuit',):
                caption = '本机只有星光追寻点位，请切换到“只读领航”或按 F2 查看路线。'
            else:
                caption = '下拉选择本机已有材料，也可以直接输入材料编号。'
        self.text(x, y + 382, caption, 15, DEEP, False)
        self.place_control(self.trace_box, x, y + 419, 240, 38)
        self.start.configure(text='开始领航' if assist else '开始采集')
        self.place_control(self.start, x, y + 509, 235, 54)
        self.text(x + 257, y + 521, '保持游戏在前台，确保画面无遮挡。', 15, MUTED, False)
        self.text(x + 257, y + 551, 'F12 或 End 停止领航' if assist else 'F12 或 End 紧急停止', 16, TEAL if assist else CAUTION)

    def tool_panel(self, x, y):
        self.headline(x, y, '离线工具', '不连接游戏')
        self.action_row(x, y + 230, '浏览地图与轨迹', '对比模拟路线，回放已有记录或导入本地轨迹。', self.preview)
        self.action_row(x, y + 327, '检查画面标记', '打开本地截图，框选识别区域并保存标定配置。', self.calibrate)
        self.text(x + 4, y + 414, '模拟一次采集', 19)
        self.text(x + 4, y + 446, '用两个示例点演练导航与采集流程，无需准备地图。', 15, MUTED, False)
        self.start.configure(text='开始模拟')
        self.place_control(self.start, x, y + 509, 235, 54)
        self.place_control(self.trace_box, x + 258, y + 517, 250, 38)

    def running_panel(self, x, y):
        activity = self.activity
        offline = self.settings
        read_only = activity in ('record', 'cave', 'assist')
        title = self.activities.get(activity, '离线模拟' if offline else self.modes[self.mode.get()])
        badge = '不连接游戏' if offline else ('只读画面' if read_only else '会控制游戏')
        self.headline(x, y, title, badge, live=not (offline or read_only))
        self.text(x, y + 210, '任务进度', 19)
        state = '正在停止' if self.cancel.instate(['disabled']) else '运行中'
        self.text(x + 680, y + 210, state, 16, BERRY, anchor='e', tag='run-state')
        self.rounded(x, y + 244, 680, 244, FROST, 18, border=RULE)
        self.place_control(self.readout, x + 22, y + 262, 636, 206)
        self.place_control(self.cancel, x, y + 533, 220, 58)
        notice = '模拟结束后可查看结果。' if offline else 'F12 或 End 可随时停止'
        if activity == 'record':
            notice = 'F12 或 End 停止并保存录制'
        self.text(x + 248, y + 562, notice, 17, MUTED if offline else DEEP)
