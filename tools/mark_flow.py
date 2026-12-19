"""在本地截图上拖框，生成画面标记。可附上同一张图对应的六项心愿 JSON。"""

import argparse
import json
import os
import shutil
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog

from PIL import Image, ImageTk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.cli_encoding import configure_utf8_streams
from tasks.daily_plan import validate_daily
from tasks.visual_flow import Markers, image


class CrossDrivePathError(ValueError):
    """截图与配置文件位于不同 Windows 驱动器且未启用自动复制时抛出的友好异常。"""


def copy_screenshot_alongside(profile, screenshot):
    """将跨盘截图安全复制到配置文件同目录（若同名不同内容则自动去重命名）。"""
    profile = Path(profile)
    screenshot = Path(screenshot)
    profile.parent.mkdir(parents=True, exist_ok=True)
    src_bytes = screenshot.read_bytes()
    candidate = profile.parent / screenshot.name
    idx = 1
    while candidate.exists():
        if candidate.is_file() and candidate.read_bytes() == src_bytes:
            return candidate
        candidate = profile.parent / f'{screenshot.stem}_{idx}{screenshot.suffix}'
        idx += 1
    shutil.copy2(screenshot, candidate)
    return candidate


def _resolve_screenshot_relpath(profile, screenshot, *, copy_cross_drive=False):
    profile = Path(profile)
    screenshot = Path(screenshot)
    try:
        return os.path.relpath(screenshot, profile.parent), screenshot
    except ValueError as exc:
        if copy_cross_drive:
            copied = copy_screenshot_alongside(profile, screenshot)
            return os.path.relpath(copied, profile.parent), copied
        raise CrossDrivePathError(
            f'截图与配置位于不同磁盘驱动器，无法生成相对路径（{screenshot} -> {profile.parent}）；'
            '请先将截图复制到配置同目录，或在保存时选择自动复制到配置旁。'
        ) from exc


def delete_mark(profile, name):
    """从标定配置 JSON 中删除指定名称的标记（并清理 daily 中对该标记的引用）。"""
    profile = Path(profile)
    if not profile.is_file():
        raise FileNotFoundError(f'配置文件不存在：{profile}')
    data = json.loads(profile.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or not isinstance(data.get('markers'), dict):
        raise ValueError('配置文件缺少有效的 markers 字段')
    markers = data['markers']
    if name not in markers:
        return False
    del markers[name]
    daily = data.get('daily')
    if isinstance(daily, dict):
        for field in ('score', 'energy', 'stock_units'):
            mapping = daily.get(field)
            if isinstance(mapping, dict):
                mapping.pop(name, None)
        rows = daily.get('rows')
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    row.pop(name, None)
    profile.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')
    return True


def save_marks(profile, screenshot, boxes, wishes=None, *, overwrite=False, copy_cross_drive=False):
    profile = Path(profile)
    screenshot = Path(screenshot)
    data = json.loads(profile.read_text(encoding='utf-8-sig')) if profile.exists() else {}
    if not isinstance(data, dict):
        raise ValueError('配置文件根节点必须为 JSON 对象')
    filename, _resolved_src = _resolve_screenshot_relpath(
        profile, screenshot, copy_cross_drive=copy_cross_drive
    )
    added = {name: [filename, *coords] for name, coords in boxes.items()}
    templates = Markers(profile.parent, added)
    markers = data.setdefault('markers', {})
    if not isinstance(markers, dict):
        raise ValueError('配置文件中的 markers 字段无效')
    if not overwrite and (set(added) & set(markers)):
        raise ValueError('同名标记已存在，请选用新名称')
    if wishes is not None:
        validate_daily(wishes)
        if 'route' in data or 'pursuit' in data:
            raise ValueError('请为心愿单独创建配置')
        names = list(added)
        has_stock = 'stock_units' in wishes
        if has_stock and len(names) != 9:
            raise ValueError('含库存时须在六条心愿之后单独框选可兑份数')
        if not has_stock and len(names) != 8:
            raise ValueError('须依次框选积分、体力和六条心愿')
        daily = data.setdefault(
            'daily',
            {
                'score': {},
                'energy': {},
                'rows': [{} for _ in range(6)],
                'exchange_seconds': wishes['exchange_seconds'],
            },
        )
        if has_stock:
            for other in names[:8]:
                templates.require_independent([names[8], other])
            daily.setdefault('stock_units', {})[names[8]] = wishes['stock_units']
        for i, field in enumerate(('score', 'energy')):
            daily[field][names[i]] = wishes[field]
        for i, wish in enumerate(wishes['wishes']):
            daily['rows'][i][names[i + 2]] = wish
        data.setdefault('recipes', {})
    markers.update(added)
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')


def main():
    configure_utf8_streams()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', type=Path)
    parser.add_argument('screenshot', type=Path)
    parser.add_argument('--wishes', type=Path)
    args = parser.parse_args()
    wishes = None
    labels = ['当前积分', '现有体力', *[f'第 {i + 1} 条心愿（含积分、进度和状态）' for i in range(6)]]
    if args.wishes:
        wishes = json.loads(args.wishes.read_text(encoding='utf-8-sig'))
        validate_daily(wishes)
        if 'stock_units' in wishes:
            labels.append('材料可兑份数（含 0）')
    try:
        screenshot = Image.fromarray(image(args.screenshot)[:, :, ::-1])
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    root = tk.Tk()
    root.title('星海导航 · 画面标定')
    help_text = tk.StringVar()
    tk.Label(root, textvariable=help_text, fg='#fff8fa', bg='#301c44', pady=8).pack(fill='x')
    canvas = tk.Canvas(root, width=960, height=540, highlightthickness=0)
    canvas.pack()
    photo = ImageTk.PhotoImage(screenshot)
    canvas.create_image(0, 0, image=photo, anchor='nw')
    boxes = {}
    start = (0, 0)

    def refresh():
        canvas.delete('rect')
        for x, y, w, h in boxes.values():
            canvas.create_rectangle(x, y, x + w, y + h, outline='#f53785', width=2, tags='rect')
        target = '自定义标记' if wishes is None else (labels[len(boxes)] if len(boxes) < len(labels) else '已选完')
        help_text.set(f'拖框选取 {target}　｜　已选 {len(boxes)} 项　｜　退格撤销　回车保存　Esc 取消')

    def press(event):
        nonlocal start
        start = event.x, event.y

    def drag(event):
        canvas.delete('drag')
        canvas.create_rectangle(*start, event.x, event.y, outline='#ffe38d', width=2, tags='drag')

    def finish(event):
        canvas.delete('drag')
        if wishes is not None and len(boxes) >= len(labels):
            return
        x, y = start
        box = [min(x, event.x), min(y, event.y), abs(x - event.x), abs(y - event.y)]
        if min(box[2:]) < 8:
            return
        name = (
            f'{args.screenshot.stem}/{len(boxes)}'
            if wishes is not None
            else simpledialog.askstring('标记', '输入唯一名称，例如 入口、已漂浮、balance/87', parent=root)
        )
        if name and name not in boxes:
            boxes[name] = box
        refresh()

    def save(_event):
        if not boxes:
            return
        try:
            save_marks(args.profile, args.screenshot, boxes, wishes)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            messagebox.showerror('未保存', str(exc))
            return
        root.destroy()

    def undo(_event):
        if boxes:
            boxes.popitem()
        refresh()

    canvas.bind('<Button-1>', press)
    canvas.bind('<B1-Motion>', drag)
    canvas.bind('<ButtonRelease-1>', finish)
    root.bind('<BackSpace>', undo)
    root.bind('<Return>', save)
    root.bind('<Escape>', lambda _: root.destroy())
    refresh()
    root.mainloop()


if __name__ == '__main__':
    main()
