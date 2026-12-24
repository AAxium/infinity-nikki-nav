"""手动录入当天六项心愿，计算满奖计划。"""

from datetime import date
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from time import perf_counter
import tkinter as tk
from tkinter import filedialog, font, ttk
from typing import Optional
from uuid import uuid4

from console.tide import INK, MUTED, PAPER
from console.visual import DEEP, FONT, OceanPage, Readout
from tasks.daily_plan import KINDS, TARGET, describe_plan, plan_daily, validate_daily

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'daily_wishes.json'
DEFAULT_DRAFT = ROOT / 'cache' / 'daily_wishes_draft.json'
LABELS = {label: key for key, label in KINDS.items()}
KIND_FIELDS = {
    'task': ('seconds',),
    'sweep': ('seconds', 'energy'),
    'energy': ('energy',),
    'done': (),
    'unavailable': (),
}
SCREENSHOT_FILETYPES = [('截图', '*.png *.jpg *.jpeg')]


def _integer(text, field):
    value = text.strip()
    if not value.isdecimal():
        raise ValueError(f'{field}请填写非负整数')
    return int(value)


class DailyPanel(OceanPage):
    def __init__(self, parent, draft_path: Optional[Path] = DEFAULT_DRAFT):
        super().__init__(parent, 1)
        self.draft_path: Optional[Path] = Path(draft_path) if draft_path is not None else None
        self.last_profile: str = ''
        self._before_example = None
        self._matches_example = False
        self._populating = True
        self._draft_job = None
        self._draft_dirty = False
        self._scanning = False
        self._scan_poll_job = None
        self._scan_done_var = None
        self._scan_thread = None

        self.form = ttk.Frame(self)
        self.form.columnconfigure(0, weight=1)
        self.form.rowconfigure(4, weight=1)
        self.result = tk.StringVar(self)
        self.field_font = font.Font(self, family=FONT, size=-14)
        self.rows = []
        self.row_widgets = []
        self.dial = None
        self.scan_button = None
        summary = ttk.Frame(self.form)
        summary.grid(row=0, column=0, sticky='w')
        self.totals = {}
        self.summary_entries = {}
        for key, label, default in [
            ('score', '当前积分', ''),
            ('energy', '现有体力', ''),
            ('exchange_seconds', '兑换秒数', '30'),
            ('stock_units', '可兑份数', ''),
        ]:
            ttk.Label(summary, text=label).pack(side='left')
            var = tk.StringVar(self, value=default)
            self.totals[key] = var
            entry = ttk.Entry(summary, width=5, textvariable=var, font=self.field_font, style='Wish.TEntry')
            entry.pack(side='left', padx=(5, 16))
            self.summary_entries[key] = (entry, label)
            var.trace_add('write', self._on_field_write)

        self.totals['score'].trace_add('write', self._on_score_write)
        table = ttk.Frame(self.form)
        table.grid(row=1, column=0, sticky='ew', pady=(8, 4))
        for column, weight in enumerate((36, 21, 13, 17, 13), 1):
            table.columnconfigure(column, weight=weight, uniform='wishes')
        for col, title in enumerate(('', '心愿名称', '类型', '积分', '预计秒数', '体力')):
            ttk.Label(table, text=title).grid(row=0, column=col, sticky='w', padx=3)
        for i in range(1, 7):
            row_idx = i - 1
            ttk.Label(table, text=str(i)).grid(row=i, column=0)
            row = {}
            widgets = {}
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
                widgets[key] = widget
                if key == 'kind':
                    var.trace_add('write', lambda *_, idx=row_idx: self._on_kind_write(idx))
                var.trace_add('write', self._on_field_write)
            self.rows.append(row)
            self.row_widgets.append(widgets)
            self._sync_row_fields(row_idx)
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
            ('载入示例', self.toggle_example),
        ]:
            style = 'Primary.TButton' if label == '计算满奖方案' else 'TButton'
            btn = ttk.Button(buttons, text=label, style=style, width=-7, cursor='hand2', command=command)
            btn.pack(side='left', padx=(0, 6))
            if label == '读截图':
                self.scan_button = btn
            if label == '载入示例':
                self.example_button = btn
        self.report = Readout(self.form, self.result, DEEP)
        self.report.grid(row=4, column=0, sticky='nsew')
        self.bind('<Destroy>', self._on_destroy, add='+')
        if self.load_draft():
            self._matches_example = self.matches_example()
        self._populating = False
        self.invalidate(mark_dirty=False)

    def _on_field_write(self, *_):
        if not self._populating:
            if self._matches_example and self._before_example is None:
                self._matches_example = False
                self.update_heading()
            self.invalidate()

    def _on_score_write(self, *_):
        if not self._populating:
            self.score_changed()

    def _on_kind_write(self, index):
        self._sync_row_fields(index)

    def _sync_row_fields(self, index):
        row = self.rows[index]
        widgets = self.row_widgets[index]
        kind = LABELS.get(row['kind'].get(), 'task')
        needed = KIND_FIELDS.get(kind, ())
        for field in ('seconds', 'energy'):
            widgets[field].configure(state='normal' if field in needed else 'disabled')

    def _cancel_draft_timer(self):
        if self._draft_job is not None:
            try:
                self.after_cancel(self._draft_job)
            except tk.TclError:
                pass
            self._draft_job = None

    def _schedule_draft_save(self):
        if self.draft_path is None:
            return
        self._cancel_draft_timer()
        try:
            self._draft_job = self.after(300, self.save_draft)
        except tk.TclError:
            self._draft_job = None

    def _cancel_scan_poll(self):
        if self._scan_poll_job is not None:
            try:
                self.after_cancel(self._scan_poll_job)
            except tk.TclError:
                pass
            self._scan_poll_job = None

    def _on_destroy(self, event):
        if event.widget is not self:
            return
        if self._draft_dirty:
            self.save_draft()
        else:
            self._cancel_draft_timer()
        self._cancel_scan_poll()
        self._scanning = False
        if self._scan_done_var is not None:
            try:
                self._scan_done_var.set(True)
            except tk.TclError:
                pass
            self._scan_done_var = None

    def on_hide(self, _event=None):
        if self._draft_dirty:
            self.save_draft()
        else:
            self._cancel_draft_timer()
        super().on_hide(_event)

    def _draft_payload(self):
        return {
            'version': 1,
            'date': date.today().isoformat(),
            'last_profile': self.last_profile,
            'totals': {key: var.get() for key, var in self.totals.items()},
            'wishes': [
                {
                    'name': row['name'].get(),
                    'kind': LABELS.get(row['kind'].get(), 'task'),
                    'points': row['points'].get(),
                    'seconds': row['seconds'].get(),
                    'energy': row['energy'].get(),
                }
                for row in self.rows
            ],
        }

    def save_draft(self) -> bool:
        self._cancel_draft_timer()
        self._draft_dirty = False
        if self.draft_path is None or self._before_example is not None:
            return False
        payload = self._draft_payload()
        tmp = None
        try:
            self.draft_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.draft_path.with_name(f'.{self.draft_path.name}.{uuid4().hex}.tmp')
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(tmp, self.draft_path)
            return True
        except OSError:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            return False

    def load_draft(self) -> bool:
        if self.draft_path is None:
            return False
        try:
            if not self.draft_path.is_file():
                return False
            raw = json.loads(self.draft_path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            return False
        if not isinstance(raw, dict):
            return False
        last_profile = raw.get('last_profile')
        if isinstance(last_profile, str):
            self.last_profile = last_profile
        totals = raw.get('totals')
        wishes = raw.get('wishes')
        if not isinstance(totals, dict) and not isinstance(wishes, list):
            return bool(self.last_profile)
        was_populating = self._populating
        self._populating = True
        try:
            if isinstance(totals, dict):
                for key, var in self.totals.items():
                    if key in totals and totals[key] is not None:
                        var.set(str(totals[key]))
            if isinstance(wishes, list):
                for idx, row in enumerate(self.rows):
                    wish = wishes[idx] if idx < len(wishes) and isinstance(wishes[idx], dict) else {}
                    for key, var in row.items():
                        if key == 'kind':
                            kind_key = wish.get('kind', 'task')
                            var.set(KINDS.get(kind_key, KINDS['task']))
                        else:
                            val = wish.get(key, '')
                            var.set('' if val is None else str(val))
                    self._sync_row_fields(idx)
        finally:
            self._populating = was_populating
        return True

    def _score_display(self):
        value = self.totals['score'].get().strip() or '0'
        valid = value.isdecimal() and len(value) <= 4
        label = value if valid else '—'
        target = -359.99 * min(1, int(value) / TARGET) if valid else 0
        return label, target

    def content(self, x, y):
        is_resize = self.dial is not None and self.prepared is None
        size = max(12, round(14 * self.s))
        self.field_font.configure(size=-size)
        style = ttk.Style(self)
        for name in ('Wish.TEntry', 'Wish.TCombobox'):
            style.configure(name, padding=max(1, round(5 * self.s) - 3), fieldbackground=PAPER,
                            bordercolor='#e4c5d3', lightcolor=PAPER, darkcolor=PAPER)
        style.map('Wish.TEntry', fieldbackground=[('disabled', '#f1e8ec')], foreground=[('disabled', MUTED)],
                  bordercolor=[('focus', DEEP), ('disabled', '#f1e8ec')])
        style.configure('TLabel', font=(FONT, -size))
        self.report.box.configure(font=(FONT, -size))
        self.text(x + 407, y + 122, '', 31, tag=('headline', 'wish-title'))
        self.text(x + 565, y + 127, '', 15, MUTED, False, tag=('headline', 'wish-note'))
        self.update_heading()
        self.place_control(self.form, x + 407, y + 171, 687, 515)
        cx, cy = x * 0.6 + 153, y + 335
        self.ring(cx, cy, 116, '#ffc7db', 2, tag='dial')
        self.ring(cx, cy, 103, '#ffaccc', 1, tag='dial')
        for i in range(36):
            self.arc(cx, cy, 110, 10 * i, 1.3, PAPER, 2, tag='dial')
        label_text, target_extent = self._score_display()
        self.dial = self.arc(cx, cy, 116, 90, target_extent if is_resize else 0, PAPER, 7, tag='dial')
        self.star(cx, cy - 116, 12, '#ffe096', tag='dial')
        self.text(cx, cy - 56, '当前积分', 15, INK, tag='dial', anchor='center')
        self.score_label = self.text(
            cx,
            cy - 2,
            label_text if is_resize else '0',
            55,
            INK,
            latin=True,
            italic=True,
            tag='dial',
            anchor='center',
        )
        self.text(cx, cy + 52, f'目标   /   {TARGET}', 15, INK, tag='dial', anchor='center')
        self.score_changed(enter=not is_resize)
        self.rounded(x + 34, self.water.height - 66, 240, 40, '#fff6fa', 15)
        self.text(x + 154, self.water.height - 46, 'Ctrl + Tab   返回任务主页', 14, MUTED, anchor='center')

    def score_changed(self, *_, enter=False):
        if not self.dial or (self._populating and not enter):
            return
        self.cancel_timer('motion')
        label_text, target = self._score_display()
        self.itemconfigure(self.score_label, text=label_text)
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

    def next_empty_field(self):
        """按画面顺序定位漏填项。非空值仍由原有的规划器校验。"""
        for key in ('score', 'energy', 'exchange_seconds'):
            if not self.totals[key].get().strip():
                entry, label = self.summary_entries[key]
                return entry, f'请填写{label}。'
        fields = {'name': '心愿名称', 'points': '积分', 'seconds': '预计秒数', 'energy': '体力'}
        for index, row in enumerate(self.rows):
            kind = LABELS.get(row['kind'].get(), 'task')
            for field in ('name', 'points', *KIND_FIELDS[kind]):
                if not row[field].get().strip():
                    return self.row_widgets[index][field], f'请填写第 {index + 1} 项的{fields[field]}。'
        return None, '已填写六项心愿。点击“计算满奖方案”查看推荐顺序和体力分配。'

    def invalidate(self, *_, mark_dirty=True):
        if self._populating:
            return
        entry, hint = self.next_empty_field()
        if entry is self.summary_entries['score'][0]:
            hint += '没有积分可填 0。第一次使用可以载入示例。'
        self.result.set(hint)
        if mark_dirty and self._before_example is None:
            self._draft_dirty = True
            self._schedule_draft_save()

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
            kind = LABELS[row['kind'].get()]
            needed = KIND_FIELDS.get(kind, ())
            wish = {'name': row['name'].get().strip(), 'kind': kind}
            points = row['points'].get().strip()
            if points:
                wish['points'] = _integer(points, f'第 {i} 项积分')
            for key, label in [('seconds', '预计秒数'), ('energy', '体力')]:
                if key not in needed:
                    continue
                value = row[key].get().strip()
                if value:
                    wish[key] = _integer(value, f'第 {i} 项{label}')
            data['wishes'].append(wish)
        return data

    def calculate(self):
        self.save_draft()
        entry, hint = self.next_empty_field()
        if entry is not None:
            self.result.set(hint)
            entry.focus_set()
            return
        try:
            self.result.set(describe_plan(plan_daily(self.read())))
        except ValueError as exc:
            self.result.set(str(exc))

    def _set_scan_button_state(self, state):
        if self.scan_button is not None:
            try:
                self.scan_button.configure(state=state)
            except tk.TclError:
                pass

    def scan(self, *, wait: bool = True):
        if self._scanning:
            return
        profile_kwargs = {
            'parent': self,
            'title': '选择心愿标定配置',
            'filetypes': [('配置', '*.json')],
        }
        if self.last_profile:
            prev = Path(self.last_profile)
            if prev.parent.is_dir():
                profile_kwargs['initialdir'] = str(prev.parent)
                if prev.is_file():
                    profile_kwargs['initialfile'] = prev.name
        profile = filedialog.askopenfilename(**profile_kwargs)
        if not profile:
            return
        screenshot = filedialog.askopenfilename(
            parent=self, title='选择当天心愿截图', filetypes=SCREENSHOT_FILETYPES
        )
        if not screenshot:
            return

        self.last_profile = str(profile)
        self.save_draft()
        self._scanning = True
        self._set_scan_button_state('disabled')
        self.result.set('正在后台识别截图…')
        outbox: SimpleQueue = SimpleQueue()
        done_var = tk.BooleanVar(self, value=False)
        self._scan_done_var = done_var

        def _worker():
            try:
                from core.reference_frame import load_source
                from tasks.visual_flow import load_profile, read_daily

                config, markers = load_profile(profile)
                data = read_daily(config['daily'], markers, load_source(screenshot))
                outbox.put((data, None))
            except Exception as exc:  # noqa: BLE001
                outbox.put((None, exc))

        def _poll():
            self._scan_poll_job = None
            try:
                data, error = outbox.get_nowait()
            except Empty:
                if self.winfo_exists():
                    self._scan_poll_job = self.after(10, _poll)
                return
            self._scanning = False
            self._scan_done_var = None
            try:
                if not self.winfo_exists():
                    return
                self._set_scan_button_state('normal')
                if error is not None:
                    self.result.set(f'截图识别失败，已保留原表格　{error}')
                else:
                    self.populate(data)
                    self.calculate()
            finally:
                try:
                    done_var.set(True)
                except tk.TclError:
                    pass

        worker = Thread(target=_worker, daemon=True, name='daily-scan')
        self._scan_thread = worker
        worker.start()
        _poll()
        if wait and not done_var.get():
            try:
                self.wait_variable(done_var)
            except tk.TclError:
                pass

    def matches_example(self):
        # 兼容旧版已将示例写入自动存档的情况，不凭相似度删除或替换草稿。
        try:
            return self.read() == json.loads(EXAMPLE.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            return False

    def update_heading(self):
        if self._before_example is not None:
            title = '示例心愿'
            note = '练习不会覆盖草稿。想保留修改，请点“另存为”。'
        elif self._matches_example:
            title = '心愿草稿'
            note = '这份草稿与内置示例相同，请核对今天的心愿。'
        else:
            title = '今日心愿'
            note = '填好六项心愿，再计算满奖方案。读截图需要配套标定文件。'
        self.itemconfigure('wish-title', text=title)
        self.itemconfigure('wish-note', text=note)
        self.example_button.configure(text='返回草稿' if self._before_example is not None else '载入示例')

    def toggle_example(self):
        self.show_example(self._before_example is None)

    def show_example(self, enable):
        if enable and self._before_example is None:
            self.load(EXAMPLE)
        elif not enable and self._before_example is not None:
            self.populate(self._before_example, save_draft=False)

    def load(self, path=None):
        path = path or filedialog.askopenfilename(parent=self, filetypes=[('心愿文件', '*.json')])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
            validate_daily(data)
            example = Path(path).resolve() == EXAMPLE
        except (OSError, ValueError) as exc:
            self.result.set(f'导入失败　{exc}')
            return
        self.populate(data, example=example)
        self.result.set('点击“计算满奖方案”试算，完成后可返回草稿。' if example else '已导入，请核对后计算。')

    def populate(self, data, *, save_draft=True, example=False):
        if example and self._before_example is None:
            # 保留未填完的文本及暂时禁用的栏目，不能用只接受合法数值的 read()。
            if self._draft_dirty:
                self.save_draft()
            raw = self._draft_payload()
            self._before_example = {**raw['totals'], 'wishes': raw['wishes']}
        elif not example:
            self._before_example = None
        self._populating = True
        try:
            for key, var in self.totals.items():
                val = data.get(key, '')
                var.set('' if val is None else str(val))
            wishes = data.get('wishes', [])
            for idx, row in enumerate(self.rows):
                wish = wishes[idx] if idx < len(wishes) else {}
                for key, var in row.items():
                    if key == 'kind':
                        kind_key = wish.get('kind', 'task')
                        var.set(KINDS.get(kind_key, KINDS['task']))
                    else:
                        val = wish.get(key, '')
                        var.set('' if val is None else str(val))
                self._sync_row_fields(idx)
        finally:
            self._populating = False
        self._matches_example = not example and self.matches_example()
        self.update_heading()
        self.score_changed()
        self.invalidate(mark_dirty=False)
        if save_draft and not example:
            self.save_draft()

    def save(self):
        try:
            data = self.read()
            validate_daily(data)
            path = filedialog.asksaveasfilename(
                parent=self, defaultextension='.json', filetypes=[('心愿文件', '*.json')]
            )
            if path:
                Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
                self.save_draft()
                self.result.set('已保存心愿表。')
        except (OSError, ValueError) as exc:
            self.result.set(f'保存失败　{exc}')
