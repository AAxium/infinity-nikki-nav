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
from tools.mark_flow import CrossDrivePathError, delete_mark, save_marks


def inspect_marks(config, markers, frame):
    if not isinstance(config, dict) or not isinstance(config.get("markers"), dict):
        raise ValueError("配置文件缺少有效的 markers 字段，请检查标定 JSON。")
    numbers = {}
    daily_cfg = config.get("daily")
    if isinstance(daily_cfg, dict):
        for field in ("score", "energy", "stock_units"):
            mapping = daily_cfg.get(field)
            if isinstance(mapping, dict):
                numbers.update(mapping)
    for name, (_, x, y, w, h) in config["markers"].items():
        parts = name.split("/")
        group = parts[0]
        value = parts[1] if len(parts) >= 2 else ""
        expected = numbers.get(name)
        if expected is None and group in ("balance", "cost", "count") and value.isdecimal():
            expected = int(value)
        rect = (x, y, w, h)
        matched = markers.matches(frame, name, numeric=expected is not None)
        ok = matched
        result = "匹配" if matched else "未匹配"
        if expected is not None:
            digits = read_digits(crop(frame, rect))
            if digits is None:
                result += " · 数字待核"
            elif int(digits) != expected:
                if matched:
                    result = f"误匹配高危冲突 · 读到 {digits}"
                else:
                    result = f"未匹配(数值冲突) · 读到 {digits}"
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
        self.results = []
        self._source_rgb = None
        self._source_token = 0
        self._photo_cache_key = None
        self.photo = None
        self._resize_job = None
        self._selected_marker_name = None
        self.scale = 1.0
        self.dx = self.dy = 0.0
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
        self.delete_button = ttk.Button(
            side,
            text="删除选中标记",
            command=self.delete_selected,
            state="disabled",
        )
        self.delete_button.grid(row=7, sticky="ew", pady=(6, 0))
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
        self.canvas.bind("<Configure>", self._schedule_draw)
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.finish)
        self.bind("<Escape>", lambda _: self.destroy())
        self.grab_set()

    def destroy(self):
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except tk.TclError:
                pass
            self._resize_job = None
        super().destroy()

    def _schedule_draw(self, event=None):
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except tk.TclError:
                pass
        self._resize_job = self.after(60, self._run_scheduled_draw)

    def _run_scheduled_draw(self):
        self._resize_job = None
        if self.winfo_exists():
            self.draw()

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
            if profile:
                cfg, markers = load_profile(profile)
                results = list(inspect_marks(cfg, markers, frame))
            else:
                results = []
        except KeyError as exc:
            missing = exc.args[0] if exc.args else str(exc)
            if missing == "markers":
                msg = "配置文件缺少 markers 字段，请选择有效的标定配置 JSON。"
            else:
                msg = f"标定配置缺少必要字段：{missing}"
            self.note.configure(text=msg)
            messagebox.showerror("未加载", msg, parent=self)
            return
        except (
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            cv2.error,
        ) as exc:
            self.note.configure(text=f"加载失败：{exc}")
            messagebox.showerror("未加载", str(exc), parent=self)
            return
        self.source, self.profile, self.results, self.frame = (
            Path(source),
            Path(profile) if profile else None,
            results,
            frame,
        )
        self._source_rgb = Image.fromarray(frame[:, :, ::-1])
        self._source_token += 1
        self._photo_cache_key = None
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except tk.TclError:
                pass
            self._resize_job = None
        self.selection = self.origin = self._selected_marker_name = None
        self.name.delete(0, "end")
        self.save_button.configure(state="disabled")
        self.delete_button.configure(state="disabled")
        self.detail.configure(text="拖框查看数字")
        self.coords.configure(text="坐标按 960 × 540 保存")
        self.caption.configure(
            text=f"{frame.shape[1]} × {frame.shape[0]}   /   {self.source.name[:24]}"
        )
        self.items.delete(0, "end")
        high_risk = 0
        for i, (name, _, status, ok) in enumerate(results):
            self.items.insert("end", f" {i + 1}   {status}   {name}")
            if "高危冲突" in status:
                high_risk += 1
                self.items.itemconfigure(i, fg="#b00020")
            else:
                self.items.itemconfigure(i, fg="#126b62" if ok else BERRY)
        summary_text = f"模板匹配   {sum(r[3] for r in results)} / {len(results)}"
        if high_risk:
            summary_text += f"   高危冲突 {high_risk}"
        self.summary.configure(text=summary_text)
        self.note.configure(
            text=(self.profile.name[:30] if self.profile else "尚未加载配置")
            + "   /   紧框单行整数，四周留白。识别结果不参与自动操作。"
        )
        self.draw()

    def draw(self, event=None):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if not self.source or self._source_rgb is None:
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
        target_w = max(1, round(960 * self.scale))
        target_h = max(1, round(540 * self.scale))
        cache_key = (self._source_token, target_w, target_h)
        if cache_key != self._photo_cache_key or self.photo is None:
            img = self._source_rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
            self.photo = ImageTk.PhotoImage(img, master=self)
            self._photo_cache_key = cache_key
        c.create_image(self.dx, self.dy, image=self.photo, anchor="nw")
        for i, (_, rect, status, ok) in enumerate(self.results):
            left, top, right, bottom = self.bounds(rect)
            color = "#ff3b5c" if "高危冲突" in status else ("#65f6c7" if ok else "#ff729f")
            c.create_rectangle(left, top, right, bottom, outline=color, width=2)
            label_anchor = "nw" if top < 14 else "sw"
            label_y = top + 2 if top < 14 else top - 1
            c.create_text(
                left + 2,
                label_y,
                text=str(i + 1),
                anchor=label_anchor,
                fill=color,
                font=(FONT, -13, "bold"),
            )
        if self.selection:
            c.create_rectangle(
                *self.bounds(self.selection),
                outline="#ffe078",
                width=3,
                tags="selection",
            )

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
            rx, ry, rw, rh = min(x, a), min(y, b), abs(a - x), abs(b - y)
            self.canvas.delete("drag")
            self.canvas.create_rectangle(
                *self.bounds((rx, ry, rw, rh)),
                outline="#ffe078",
                width=2,
                tags="drag",
            )
            self.coords.configure(text=f"拖框中  {rx}, {ry}     尺寸  {rw} × {rh}")

    def finish(self, e):
        if self.origin:
            x, y = self.origin
            a, b = self.point(e)
            self.origin = None
            self.canvas.delete("drag")
            rw, rh = abs(a - x), abs(b - y)
            if min(rw, rh) >= 8:
                self.items.selection_clear(0, "end")
                self._selected_marker_name = None
                self.show((min(x, a), min(y, b), rw, rh), True)
            else:
                self.note.configure(
                    text=f"选框过小（{rw} × {rh}），宽高均须至少 8 px（960 × 540 坐标），请重新拖框。"
                )
                if self.selection:
                    self.coords.configure(text="位置  %s, %s     尺寸  %s × %s" % self.selection)
                else:
                    self.coords.configure(text="坐标按 960 × 540 保存")

    def select(self, event):
        if self.items.curselection():
            idx = self.items.curselection()[0]
            marker_name, rect, *_ = self.results[idx]
            self._selected_marker_name = marker_name
            self.show(rect, False, marker_name=marker_name)

    def show(self, rect, new, *, marker_name=None):
        self.selection = rect
        self.name.delete(0, "end")
        if marker_name:
            self.name.insert(0, marker_name)
        self.save_button.configure(state="normal" if new else "disabled")
        self.delete_button.configure(
            state="normal" if (not new and self.profile and marker_name) else "disabled"
        )
        digits = read_digits(crop(self.frame, rect))
        self.detail.configure(text="数字预览   " + (digits or "无法确认"))
        self.coords.configure(text="位置  %s, %s     尺寸  %s × %s" % rect)
        self.draw()

    def delete_selected(self):
        if not self.profile:
            return
        name = self._selected_marker_name
        if not name and self.items.curselection():
            name = self.results[self.items.curselection()[0]][0]
        if not name:
            self.note.configure(text="请先在右侧列表选中要删除的标记。")
            return
        if not messagebox.askyesno(
            "删除标记", f"确认从 {self.profile.name} 删除标记「{name}」？", parent=self
        ):
            return
        try:
            removed = delete_mark(self.profile, name)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)
            return
        if not removed:
            self.note.configure(text=f"配置中未找到标记「{name}」。")
            return
        self.open(self.source, self.profile)
        self.note.configure(text=f"已删除标记「{name}」。")

    def save(self):
        if not self.selection:
            self.note.configure(text="请先拖框选取需要保存的区域。")
            return
        name = self.name.get().strip()
        if not name:
            self.note.configure(text="请先填写新标记名。")
            return
        path = self.profile
        overwrite = False
        if path:
            existing_names = {r[0] for r in self.results}
            if name in existing_names:
                if not messagebox.askyesno(
                    "覆盖标记", f"标记「{name}」已存在于 {path.name}，是否覆盖原范围？", parent=self
                ):
                    return
                overwrite = True
            elif not messagebox.askyesno(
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
                    text="请选择新文件名。向已有配置追加或覆盖标记请先加载配置。"
                )
                return
        try:
            save_marks(path, self.source, {name: self.selection}, overwrite=overwrite)
        except CrossDrivePathError:
            if not messagebox.askyesno(
                "跨盘保存",
                "截图与配置文件位于不同磁盘驱动器。\n是否将截图复制到配置文件同目录后继续保存？",
                parent=self,
            ):
                self.note.configure(text="已取消保存：截图与配置文件需位于同一磁盘驱动器。")
                return
            try:
                save_marks(
                    path,
                    self.source,
                    {name: self.selection},
                    overwrite=overwrite,
                    copy_cross_drive=True,
                )
            except (OSError, ValueError, TypeError, KeyError, cv2.error) as exc:
                messagebox.showerror("未保存", str(exc), parent=self)
                return
        except (OSError, ValueError, TypeError, KeyError, cv2.error) as exc:
            messagebox.showerror("未保存", str(exc), parent=self)
            return
        self.open(self.source, path)
