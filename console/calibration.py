"""桌面视觉标定中心。只读取本地图片和配置，不初始化游戏输入。"""

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageTk

from console.tide import BERRY, BLUSH, INK, MUTED, PAPER
from console.visual import FONT
from core.reference_frame import load_source
from core.vision.digit_reader import read_digits
from tasks.visual_flow import load_profile
from tools.mark_flow import save_marks


def inspect_marks(config, markers, frame):
    numbers = {}
    for field in ("score", "energy", "stock_units"):
        numbers.update(config.get("daily", {}).get(field, {}))
    for name, (_, x, y, w, h) in config["markers"].items():
        group, _, value = name.partition("/")
        expected = numbers.get(name)
        if group in ("balance", "cost", "count") and value.isdecimal():
            expected = int(value)
        rect = (x, y, w, h)
        ok = markers.matches(frame, name, numeric=expected is not None)
        result = "匹配" if ok else "未匹配"
        if expected is not None:
            digits = read_digits(crop(frame, rect))
            if digits is None:
                result += " · 数字待核"
            elif int(digits) != expected:
                result = f"冲突 · 读到 {digits}"
                ok = False
            else:
                result += f" · {digits}"
        yield name, rect, result, ok


def crop(frame, rect):
    scale = frame.shape[1] // 960
    x, y, w, h = [v * scale for v in rect]
    return frame[y : y + h, x : x + w]


class Calibration(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("星海导航  /  视觉标定中心")
        self.geometry("980x560")
        self.minsize(840, 480)
        self.transient(parent.winfo_toplevel())
        self.configure(bg=PAPER)
        self.source = self.profile = self.selection = self.origin = None
        self.scale = 0
        self.dx = self.dy = 0
        self._photo_key = None
        self.photo = None
        self.results = []
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        top = tk.Frame(self, bg=INK, padx=15, pady=10)
        top.grid(row=0, columnspan=2, sticky="ew")
        tk.Label(
            top, text="✦   视觉标定", font=(FONT, -21, "bold"), fg=PAPER, bg=INK
        ).pack(side="left")
        self.caption = tk.Label(
            top, text="本地图片   /   只读核验", bg=INK, fg=BLUSH, font=(FONT, -13)
        )
        self.caption.pack(side="left", padx=18)
        for label, action in [
            ("加载配置", self.choose_profile),
            ("打开截图", self.choose_image),
        ]:
            ttk.Button(top, text=label, command=action).pack(side="right", padx=4)
        self.canvas = tk.Canvas(
            self, bg=BLUSH, highlightthickness=0, width=1, height=1, cursor="crosshair"
        )
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=14, pady=14)
        side = tk.Frame(self, bg=PAPER, width=268)
        side.grid(row=1, column=1, sticky="ns", padx=(0, 14), pady=12)
        side.columnconfigure(0, weight=1)
        side.rowconfigure(1, weight=1)
        self.summary = tk.Label(
            side,
            text="标记核对",
            anchor="w",
            bg=PAPER,
            fg=INK,
            font=(FONT, -16, "bold"),
        )
        self.summary.grid(row=0, sticky="ew", pady=(0, 6))
        self.items = tk.Listbox(
            side,
            width=31,
            height=4,
            font=(FONT, -13),
            bd=0,
            highlightthickness=0,
            selectbackground=BERRY,
            activestyle="none",
            exportselection=False,
            bg=BLUSH,
        )
        self.items.grid(row=1, sticky="nsew")
        scroll = ttk.Scrollbar(side, command=self.items.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.items.configure(yscrollcommand=scroll.set)
        self.items.bind("<<ListboxSelect>>", self.select)
        self.detail = tk.Label(
            side,
            text="拖框查看数字",
            anchor="w",
            bg=PAPER,
            fg=BERRY,
            font=(FONT, -16, "bold"),
        )
        self.detail.grid(row=2, sticky="ew", pady=(10, 4))
        self.coords = tk.Label(
            side,
            text="坐标按 960 × 540 保存",
            anchor="w",
            bg=PAPER,
            fg=MUTED,
            font=(FONT, -13),
        )
        self.coords.grid(row=3, sticky="ew")
        tk.Label(
            side,
            text="新标记名，例如 count/4",
            anchor="w",
            bg=PAPER,
            fg=INK,
            font=(FONT, -13),
        ).grid(row=4, sticky="ew", pady=(10, 3))
        self.name = ttk.Entry(side)
        self.name.grid(row=5, sticky="ew")
        self.save_button = ttk.Button(
            side,
            text="保存当前框",
            command=self.save,
            state="disabled",
            style="Action.TButton",
        )
        self.save_button.grid(row=6, sticky="ew", pady=(9, 0))
        self.note = tk.Label(
            self,
            text="先打开游戏客户区截图，再拖框或加载 JSON。数字识别仅供核对，不会执行游戏操作。",
            anchor="w",
            bg=INK,
            fg=PAPER,
            font=(FONT, -13),
            padx=15,
            pady=9,
        )
        self.note.grid(row=2, columnspan=2, sticky="ew")
        self.canvas.bind("<Configure>", self.draw)
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.finish)
        self.bind("<Escape>", lambda _: self.destroy())
        self.grab_set()

    def choose_image(self):
        path = filedialog.askopenfilename(
            parent=self, filetypes=[("截图", "*.png *.jpg *.jpeg")]
        )
        if path:
            self.open(Path(path), self.profile)

    def choose_profile(self):
        if not self.source:
            self.note.configure(text="请先打开一张需要核对的截图。")
            return
        path = filedialog.askopenfilename(
            parent=self, filetypes=[("标定配置", "*.json")]
        )
        if path:
            self.open(self.source, Path(path))

    def open(self, source, profile=None):
        source = Path(source)
        profile = Path(profile) if profile is not None else None
        try:
            frame = load_source(source)
            results = (
                list(inspect_marks(*load_profile(profile), frame)) if profile else []
            )
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            cv2.error,
        ) as exc:
            messagebox.showerror("未加载", str(exc), parent=self)
            return
        self.source, self.profile, self.results, self.frame = (
            source,
            profile,
            results,
            frame,
        )
        self._photo_key = None
        self.selection = self.origin = None
        self.name.delete(0, "end")
        self.save_button.configure(state="disabled")
        self.detail.configure(text="拖框查看数字")
        self.coords.configure(text="坐标按 960 × 540 保存")
        self.caption.configure(
            text=f"{frame.shape[1]} × {frame.shape[0]}   /   {source.name[:24]}"
        )
        self.items.delete(0, "end")
        for i, (name, _, status, ok) in enumerate(results):
            self.items.insert("end", f" {i + 1}   {status}   {name}")
            self.items.itemconfigure(i, fg="#126b62" if ok else BERRY)
        self.summary.configure(
            text=f"模板匹配   {sum(r[3] for r in results)} / {len(results)}"
        )
        self.note.configure(
            text=(profile.name[:30] if profile else "尚未加载配置")
            + "   /   紧框单行整数，四周留白。识别结果不参与自动操作。"
        )
        self.draw()

    def draw(self, event=None):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if not self.source:
            c.create_text(
                w / 2,
                h / 2,
                text="✦   打开 1080p 或 960 × 540 截图",
                font=(FONT, -18, "bold"),
                fill=BERRY,
            )
            return
        self.scale = min(w / 960, h / 540)
        self.dx, self.dy = (w - 960 * self.scale) / 2, (h - 540 * self.scale) / 2
        target_size = (max(1, round(960 * self.scale)), max(1, round(540 * self.scale)))
        photo_key = (id(self.frame), target_size)
        if self._photo_key != photo_key:
            img = Image.fromarray(self.frame[:, :, ::-1]).resize(
                target_size, Image.Resampling.LANCZOS
            )
            self.photo = ImageTk.PhotoImage(img, master=self)
            self._photo_key = photo_key
        c.create_image(self.dx, self.dy, image=self.photo, anchor="nw")
        for i, (_, rect, _, ok) in enumerate(self.results):
            left, top, *_ = self.bounds(rect)
            color = "#65f6c7" if ok else "#ff729f"
            c.create_rectangle(*self.bounds(rect), outline=color, width=2)
            c.create_text(
                left + 2,
                top - 1,
                text=str(i + 1),
                anchor="sw",
                fill=color,
                font=(FONT, -13, "bold"),
            )
        if self.selection:
            c.create_rectangle(*self.bounds(self.selection), outline="#ffe078", width=3)

    def bounds(self, rect):
        x, y, w, h = rect
        return (
            self.dx + x * self.scale,
            self.dy + y * self.scale,
            self.dx + (x + w) * self.scale,
            self.dy + (y + h) * self.scale,
        )

    def point(self, e):
        return (
            max(0, min(960, round((e.x - self.dx) / self.scale))),
            max(0, min(540, round((e.y - self.dy) / self.scale))),
        )

    def press(self, e):
        if self.source and self.scale > 0:
            self.origin = self.point(e)

    def drag(self, e):
        if self.origin:
            x, y = self.origin
            a, b = self.point(e)
            self.canvas.delete("drag")
            self.canvas.create_rectangle(
                *self.bounds((x, y, a - x, b - y)),
                outline="#ffe078",
                width=2,
                tags="drag",
            )

    def finish(self, e):
        if self.origin:
            x, y = self.origin
            a, b = self.point(e)
            self.origin = None
            self.canvas.delete("drag")
            if min(abs(a - x), abs(b - y)) >= 8:
                self.items.selection_clear(0, "end")
                self.show((min(x, a), min(y, b), abs(a - x), abs(b - y)), True)

    def select(self, event):
        if self.items.curselection():
            self.show(self.results[self.items.curselection()[0]][1], False)

    def show(self, rect, new):
        self.selection = rect
        self.name.delete(0, "end")
        self.save_button.configure(state="normal" if new else "disabled")
        digits = read_digits(crop(self.frame, rect))
        self.detail.configure(text="数字预览   " + (digits or "无法确认"))
        self.coords.configure(text="位置  %s, %s     尺寸  %s × %s" % rect)
        self.draw()

    def save(self):
        if not self.selection:
            self.note.configure(text="请先拖框选取需要保存的区域。")
            return
        name = self.name.get().strip()
        if not name:
            self.note.configure(text="请先填写新标记名。")
            return
        path = self.profile
        if path:
            if not messagebox.askyesno(
                "追加标记", f"将「{name}」加入 {path.name}？", parent=self
            ):
                return
        else:
            target = filedialog.asksaveasfilename(
                parent=self, defaultextension=".json", filetypes=[("新配置", "*.json")]
            )
            if not target:
                return
            path = Path(target)
            if path.exists():
                self.note.configure(
                    text="请选择新文件名。向已有配置追加标记请先加载配置。"
                )
                return
        try:
            save_marks(path, self.source, {name: self.selection})
        except (OSError, ValueError, TypeError, KeyError, cv2.error) as exc:
            messagebox.showerror("未保存", str(exc), parent=self)
            return
        self.open(self.source, path)
