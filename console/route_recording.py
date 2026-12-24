"""F2 只读采样参数。所有采集工作由桌面后台线程完成。"""
from tkinter import messagebox, simpledialog, ttk

from tasks.pursuit import ROUTES
from tasks.pursuit_navigation import MAPS


class RecordingDialog(simpledialog.Dialog):
    def body(self, master):
        maps = sorted(p.parent.name for p in MAPS.glob('*/_manifest.json')
                      if p.parent.name not in ('raw', 'wishfield') and (p.parent / '_map-frame.png').is_file())
        self.area = ttk.Combobox(master, values=list(ROUTES), state='readonly')
        self.region = ttk.Combobox(master, values=['只存画面，不生成坐标', *maps], state='readonly')
        self.seconds = ttk.Spinbox(master, from_=1, to=600, increment=10)
        self.rate = ttk.Combobox(master, values=['5 帧/秒', '10 帧/秒'], state='readonly')
        self.rate.current(0)
        self.area.set('心愿洞窟')
        self.seconds.set('300')
        self.region.current(0)
        for i, (label, widget) in enumerate((('追寻分区', self.area), ('匹配底图', self.region),
                                            ('秒数 (1–600)', self.seconds), ('目标帧率', self.rate))):
            ttk.Label(master, text=label).grid(row=i, column=0, padx=10, pady=7, sticky='w')
            widget.grid(row=i, column=1, sticky='ew', padx=10)
        ttk.Label(master, text='仅在底图与当前区域一致时选择地图。\n核对洞窟动作时序可选 10 帧/秒，截图占用空间约翻倍。\n'
                              '确认后 5 秒内切回游戏，手动跑图，按 F12 或 End 结束。\n'
                              '截图可能含个人信息，保存在本机 cache/pursuit-recordings。').grid(
            row=4, columnspan=2, padx=10, pady=12, sticky='w')
        return self.area

    def validate(self):
        try:
            if self.area.get() in ROUTES and 1 <= int(self.seconds.get()) <= 600 and self.rate.current() in (0, 1):
                return True
        except ValueError:
            pass
        messagebox.showwarning('无法录制', '请选择分区，并填写 1 到 600 的整数秒数。', parent=self)
        return False

    def apply(self):
        region = self.region.get() if self.region.current() else None
        self.result = self.area.get(), region, int(self.seconds.get()), (5, 10)[self.rate.current()]
