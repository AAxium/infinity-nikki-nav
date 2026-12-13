"""手动录入当天六项心愿，计算满奖计划。"""

import json
import tkinter as tk
from pathlib import Path
from time import perf_counter
from tkinter import filedialog, font, ttk

from console.tide import BERRY, INK, MUTED, PAPER, ROSE
from console.visual import DEEP, FONT, OceanPage, Readout
from tasks.daily_plan import KINDS, TARGET, describe_plan, plan_daily, validate_daily

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'daily_wishes.json'
LABELS = {label: key for key, label in KINDS.items()}


def _integer(text, field):
    value = text.strip()
    if not value.isdecimal():
        raise ValueError(f'{field}请填写非负整数')
    return int(value)


class DailyPanel(OceanPage):
    def __init__(self, parent):
        super().__init__(parent, 1)
        self.form = ttk.Frame(self)
        self.form.columnconfigure(0, weight=1)
        self.form.rowconfigure(4, weight=1)
        self.result = tk.StringVar(self)
        self.field_font = font.Font(self, family=FONT, size=-14)
        self.rows = []
        self.dial = None
        summary = ttk.Frame(self.form)
        summary.grid(row=0, column=0, sticky='w')
        self.totals = {}
        for key, label, default in [
            ('score', '当前积分', ''),
            ('energy', '现有体力', ''),
            ('exchange_seconds', '兑换秒数', '30'),
            ('stock_units', '可兑份数', ''),
        ]:
            ttk.Label(summary, text=label).pack(side='left')
            var = tk.StringVar(self, value=default)
            self.totals[key] = var
            ttk.Entry(summary, width=5, textvariable=var, font=self.field_font, style='Wish.TEntry').pack(
                side='left', padx=(5, 16)
            )
            var.trace_add('write', self.invalidate)

        self.totals['score'].trace_add('write', self.score_changed)
        table = ttk.Frame(self.form)
        table.grid(row=1, column=0, sticky='ew', pady=(8, 4))
        for column, weight in enumerate((36, 21, 13, 17, 13), 1):
            table.columnconfigure(column, weight=weight, uniform='wishes')
        for col, title in enumerate(('', '心愿名称', '类型', '积分', '预计秒数', '体力')):
            ttk.Label(table, text=title).grid(row=0, column=col, sticky='w', padx=3)
        for i in range(1, 7):
            ttk.Label(table, text=str(i)).grid(row=i, column=0)
            row = {}
            for j, key in enumerate(('name', 'kind', 'points', 'seconds', 'energy'), 1):
                var = tk.StringVar(self)
                if key == 'kind':
                    widget = ttk.Combobox(
                        table,
                        values=list(LABELS),
                        textvariable=var,
                        state='readonly',
                        width=1,
                        font=self.field_font,
                        style='Wish.TCombobox',
                    )
                    widget.current(0)
                else:
                    widget = ttk.Entry(
                        table, textvariable=var, width=1, font=self.field_font, style='Wish.TEntry'
                    )
                widget.grid(row=i, column=j, sticky='ew', padx=2, pady=1)
                row[key] = var
                var.trace_add('write', self.invalidate)
            self.rows.append(row)
        ttk.Label(
            self.form,
            text='普通任务和扫荡填预计秒数。体力栏填单次扫荡消耗或心愿还差的体力。\n'
            '可兑份数留空按体力估算，填 0 不兑换。当前积分包含已完成心愿。',
            foreground=MUTED,
        ).grid(row=2, column=0, sticky='w')
        buttons = ttk.Frame(self.form)
        buttons.grid(row=3, column=0, sticky='ew', pady=4)
        for label, command in [
            ('计算满奖方案', self.calculate),
            ('导入', self.load),
            ('读截图', self.scan),
            ('另存为', self.save),
            ('载入示例', lambda: self.load(EXAMPLE)),
        ]:
            style = 'Primary.TButton' if label == '计算满奖方案' else 'TButton'
            ttk.Button(buttons, text=label, style=style, width=-7, cursor='hand2', command=command).pack(
                side='left', padx=(0, 6)
            )
        self.report = Readout(self.form, self.result, DEEP)
        self.report.grid(row=4, column=0, sticky='nsew')
        self.invalidate()

    def content(self, x, y):
        size = max(12, round(14 * self.s))
        self.field_font.configure(size=-size)
        style = ttk.Style(self)
        for name in ('Wish.TEntry', 'Wish.TCombobox'):
            style.configure(name, padding=max(1, round(5 * self.s) - 3))
        style.configure('TLabel', font=(FONT, -size))
        self.report.box.configure(font=(FONT, -size))
        self.text(x + 407, y + 122, '心愿规划', 32, tag='headline')
        self.text(x + 558, y + 130, 'DAILY   WISHES', 15, BERRY, latin=True, italic=True, tag='headline')
        self.star(x + 542, y + 104, 8, ROSE, tag='headline')
        self.place_control(self.form, x + 407, y + 171, 687, 515)
        cx, cy = x * 0.6 + 153, y + 335
        self.ring(cx, cy, 116, '#ffc7db', 2, tag='dial')
        self.ring(cx, cy, 103, '#ffaccc', 1, tag='dial')
        for i in range(36):
            self.arc(cx, cy, 110, 10 * i, 1.3, PAPER, 2, tag='dial')
        self.dial = self.arc(cx, cy, 116, 90, 0, PAPER, 7, tag='dial')
        self.star(cx, cy - 116, 12, '#ffe096', tag='dial')
        self.text(cx, cy - 56, '当前积分', 15, INK, tag='dial', anchor='center')
        self.score_label = self.text(
            cx, cy - 2, '0', 55, INK, latin=True, italic=True, tag='dial', anchor='center'
        )
        self.text(cx, cy + 52, f'目标   /   {TARGET}', 15, INK, tag='dial', anchor='center')
        self.score_changed(enter=True)
        self.line(BERRY, 40, self.water.height - 44, 128, self.water.height - 44, width=36)
        self.text(36, self.water.height - 44, 'Ctrl + Tab   切页', 14, PAPER)

    def score_changed(self, *_, enter=False):
        if not self.dial:
            return
        self.cancel_timer('motion')
        value = self.totals['score'].get().strip() or '0'
        valid = value.isdecimal() and len(value) <= 4
        self.itemconfigure(self.score_label, text=value if valid else '—')
        target = -359.99 * min(1, int(value) / TARGET) if valid else 0
        current = float(self.itemcget(self.dial, 'extent'))
        if current == target or not self.animated or (not enter and not self.winfo_ismapped()):
            self.itemconfigure(self.dial, extent=target)
            return
        start = perf_counter()

        def fill():
            progress = min(1, (perf_counter() - start) / 0.55)
            self.itemconfigure(self.dial, extent=target + (current - target) * (1 - progress) ** 3)
            self.motion = self.after(15, fill) if progress < 1 else None

        fill()

    def invalidate(self, *_):
        self.result.set('请填写六项心愿后计算，或载入示例试用。')

    def read(self):
        data = {
            key: _integer(var.get(), label)
            for key, var, label in (
                ('score', self.totals['score'], '当前积分'),
                ('energy', self.totals['energy'], '现有体力'),
                ('exchange_seconds', self.totals['exchange_seconds'], '兑换预计秒数'),
            )
        }
        stock = self.totals['stock_units'].get().strip()
        if stock:
            data['stock_units'] = _integer(stock, '可兑份数')
        data['wishes'] = []
        for i, row in enumerate(self.rows, 1):
            wish = {'name': row['name'].get().strip(), 'kind': LABELS[row['kind'].get()]}
            for key, label in [('points', '积分'), ('seconds', '预计秒数'), ('energy', '体力')]:
                value = row[key].get().strip()
                if value:
                    wish[key] = _integer(value, f'第 {i} 项{label}')
            data['wishes'].append(wish)
        return data

    def calculate(self):
        try:
            self.result.set(describe_plan(plan_daily(self.read())))
        except ValueError as exc:
            self.result.set(str(exc))

    def scan(self):
        import cv2

        from core.reference_frame import load_source
        from tasks.visual_flow import load_profile, read_daily

        profile = filedialog.askopenfilename(
            parent=self, title='选择心愿标定配置', filetypes=[('配置', '*.json')]
        )
        if not profile:
            return
        screenshot = filedialog.askopenfilename(
            parent=self, title='选择当天心愿截图', filetypes=[('截图', '*.png')]
        )
        if not screenshot:
            return
        try:
            config, markers = load_profile(profile)
            data = read_daily(config['daily'], markers, load_source(screenshot))
        except (OSError, KeyError, TypeError, AttributeError, ValueError, cv2.error) as exc:
            self.result.set(f'截图识别失败，已保留原表格　{exc}')
            return
        self.populate(data)
        self.calculate()

    def load(self, path=None):
        path = path or filedialog.askopenfilename(parent=self, filetypes=[('心愿文件', '*.json')])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
            validate_daily(data)
        except (OSError, ValueError) as exc:
            self.result.set(f'导入失败　{exc}')
            return
        self.populate(data)
        self.result.set('已载入模拟数据，请点击计算。' if path == EXAMPLE else '已导入，请核对后计算。')

    def populate(self, data):
        for key, var in self.totals.items():
            var.set(data.get(key, ''))
        for row, wish in zip(self.rows, data['wishes']):
            for key, var in row.items():
                var.set(KINDS[wish[key]] if key == 'kind' else wish.get(key, ''))

    def save(self):
        try:
            data = self.read()
            validate_daily(data)
            path = filedialog.asksaveasfilename(
                parent=self, defaultextension='.json', filetypes=[('心愿文件', '*.json')]
            )
            if path:
                Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
                self.result.set('已保存心愿表。')
        except (OSError, ValueError) as exc:
            self.result.set(f'保存失败　{exc}')
