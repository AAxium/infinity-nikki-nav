"""手动录入当天六项心愿，计算满奖计划。"""
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from tasks.daily_plan import KINDS, describe_plan, plan_daily, validate_daily

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'daily_wishes.json'
LABELS = {label: key for key, label in KINDS.items()}


def _integer(text, field):
    value = text.strip()
    if not value.isdecimal():
        raise ValueError(f'{field}请填写非负整数')
    return int(value)


class DailyPanel(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=18)
        self.result = tk.StringVar(self)
        self.rows = []
        summary = ttk.Frame(self)
        summary.grid(row=0, column=0, sticky='w')
        self.totals = {}
        for key, label, default in [('score', '当前积分', ''), ('energy', '现有体力', ''),
                                    ('exchange_seconds', '兑换预计秒数', '30')]:
            ttk.Label(summary, text=label).pack(side='left')
            var = tk.StringVar(self, value=default)
            self.totals[key] = var
            ttk.Entry(summary, width=7, textvariable=var).pack(side='left', padx=(5, 16))
            var.trace_add('write', self.invalidate)

        table = ttk.Frame(self)
        table.grid(row=1, column=0, sticky='ew', pady=(16, 8))
        table.columnconfigure(1, weight=1)
        for col, title in enumerate(('', '心愿名称', '类型', '积分', '预计秒数', '体力')):
            ttk.Label(table, text=title).grid(row=0, column=col, sticky='w', padx=3)
        for i in range(1, 7):
            ttk.Label(table, text=str(i)).grid(row=i, column=0)
            row = {}
            for j, (key, width) in enumerate([('name', 21), ('kind', 10), ('points', 7),
                                               ('seconds', 9), ('energy', 7)], 1):
                var = tk.StringVar(self)
                if key == 'kind':
                    widget = ttk.Combobox(table, values=list(LABELS), textvariable=var,
                                          state='readonly', width=width)
                    widget.current(0)
                else:
                    widget = ttk.Entry(table, textvariable=var, width=width)
                widget.grid(row=i, column=j, sticky='ew', padx=3, pady=3)
                row[key] = var
                var.trace_add('write', self.invalidate)
            self.rows.append(row)
        ttk.Label(self, text='普通任务和扫荡填预计秒数。扫荡填单次体力，消耗体力类填还差的体力。\n'
                             '已完成的分数须包含在当前积分里。仅读取表格，不操作游戏。').grid(
                                 row=2, column=0, sticky='w')
        buttons = ttk.Frame(self)
        buttons.grid(row=3, column=0, sticky='ew', pady=12)
        for label, command in [('计算满奖方案', self.calculate), ('导入', self.load),
                               ('另存为', self.save), ('载入示例', lambda: self.load(EXAMPLE))]:
            ttk.Button(buttons, text=label, command=command).pack(side='left', padx=(0, 6))
        ttk.Label(self, textvariable=self.result, wraplength=510, justify='left').grid(
            row=4, column=0, sticky='w')
        self.invalidate()

    def invalidate(self, *_):
        self.result.set('请填写六项心愿后计算，或载入示例试用。')

    def read(self):
        data = {key: _integer(var.get(), label) for key, var, label in (
            ('score', self.totals['score'], '当前积分'),
            ('energy', self.totals['energy'], '现有体力'),
            ('exchange_seconds', self.totals['exchange_seconds'], '兑换预计秒数'),
        )}
        data['wishes'] = []
        for i, row in enumerate(self.rows, 1):
            wish = dict(name=row['name'].get().strip(), kind=LABELS[row['kind'].get()])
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
        for key, var in self.totals.items():
            var.set(data[key])
        for row, wish in zip(self.rows, data['wishes']):
            for key, var in row.items():
                var.set(KINDS[wish[key]] if key == 'kind' else wish.get(key, ''))
        self.result.set('已载入模拟数据，请点击计算。' if path == EXAMPLE else '已导入，请核对后计算。')

    def save(self):
        try:
            data = self.read()
            validate_daily(data)
            path = filedialog.asksaveasfilename(parent=self, defaultextension='.json',
                                                filetypes=[('心愿文件', '*.json')])
            if path:
                Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
                self.result.set('已保存心愿表。')
        except (OSError, ValueError) as exc:
            self.result.set(f'保存失败　{exc}')
