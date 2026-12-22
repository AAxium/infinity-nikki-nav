"""桌面交互只使用本地 Tk，不连接游戏。"""

import tkinter as tk
import unittest
from tkinter import ttk

from console.daily import DailyPanel
from console.visual import Navigation, theme
from start_gui import MODES


class OceanMenuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            raise unittest.SkipTest(str(exc))
        try:
            cls.root.attributes('-alpha', 0.0)
        except tk.TclError:
            pass
        cls.root.geometry('920x590')
        theme(cls.root)
        cls.root.update()

    @classmethod
    def tearDownClass(cls):
        root = getattr(cls, 'root', None)
        if root is not None:
            try:
                root.destroy()
            except tk.TclError:
                pass
            cls.root = None

    def setUp(self):
        self.root = type(self).root
        self.root.animated = True
        self.root.geometry('920x590')
        self.root.update()
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill='both', expand=True)
        self.nav = Navigation(self.tabs, MODES)
        self.daily = DailyPanel(self.tabs)
        self.tabs.add(self.nav)
        self.tabs.add(self.daily)
        self.root.update()

    def tearDown(self):
        for page in (getattr(self, 'nav', None), getattr(self, 'daily', None)):
            if page is not None:
                try:
                    page.on_hide()
                except tk.TclError:
                    pass
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass
        self.root.update_idletasks()

    def test_pursuit_recording_and_run_buttons(self):
        nav = self.nav
        nav.toggle()
        nav.choose(1)
        for geometry in ['920x590', '1160x720']:
            self.root.geometry(geometry)
            self.root.update()
            self.assertEqual(nav.paths[0][1], '心愿洞窟')
            buttons = [nav.record_route, nav.sections, nav.cave, nav.guide]
            boxes = [nav.bbox(f'control-{id(widget)}') for widget in buttons]
            self.assertTrue(all(boxes))
            for button in buttons:
                self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
            self.assertLess(boxes[0][2], boxes[1][0])
            self.assertLess(boxes[1][2], boxes[2][0])
            self.assertLess(boxes[2][2], boxes[3][0])
            self.assertLessEqual(boxes[0][3], nav.winfo_height())
        nav.set_running(True)
        self.root.update()
        self.assertTrue(nav.cancel.instate(['!disabled']))
        self.assertTrue(all(b.instate(['disabled']) for b in buttons))
        nav.set_running(False)
        self.root.update()
        self.assertTrue(all(b.instate(['!disabled']) for b in buttons))

    def test_glass_cache_and_motion(self):
        nav = self.nav
        image = nav.glass_image
        nav.water.flow(0)
        petals = nav.find_withtag('petal')
        self.assertTrue(petals)
        initial = [nav.coords(item) for item in petals]
        nav.water.flow(1)
        self.assertNotEqual(initial, [nav.coords(item) for item in petals])
        nav.toggle()
        self.assertIsNone(nav.water.job)
        self.assertIs(nav.glass_image, image)
        self.root.geometry('1160x720')
        self.root.update()
        self.assertIsNot(nav.glass_image, image)
        self.assertEqual(len(nav.find_withtag('frost')), 1)
        self.assertEqual(nav.glass_image.width(), nav.winfo_width())
        self.assertEqual(nav.glass_image.height(), nav.winfo_height())

    def test_task_art_layers_and_cache(self):
        nav = self.nav
        nav.toggle()
        controls = nav.find_withtag(f'control-{id(nav.readout)}')
        self.assertEqual(len(controls), 1)
        portraits = []
        profile = nav.itemcget('profile', 'image')
        for i in (0, 1, 2, 0):
            nav.choose(i)
            self.root.update()
            items = nav.find_all()
            tags = ('frost', 'profile', 'offset-ink', 'portrait', 'selection', 'mode0')
            order = [items.index(nav.find_withtag(tag)[0]) for tag in tags]
            self.assertEqual(order, sorted(order))
            self.assertEqual(nav.find_withtag(f'control-{id(nav.readout)}'), controls)
            self.assertEqual(len(nav.find_withtag('portrait')), 1)
            self.assertEqual(nav.itemcget('profile', 'image'), profile)
            portraits.append(nav.itemcget('portrait', 'image'))
            self.assertLess(nav.bbox('portrait')[2], nav.readout.winfo_x())
            self.assertFalse(nav.find_withtag('flare'))
        self.assertEqual(len(set(portraits)), 3)
        self.assertEqual(portraits[0], portraits[-1])
        self.root.geometry('1160x720')
        self.root.update()
        self.assertNotEqual(nav.itemcget('portrait', 'image'), portraits[0])

    def test_parallax_and_interrupted_sweep(self):
        nav = self.nav
        nav.draw()
        start = nav.coords('portrait')
        profile = nav.coords('profile')
        menu = nav.bbox('mode1')
        nav.event_generate('<Motion>', x=30, y=80)
        self.assertLess(nav.coords('portrait')[0], start[0])
        self.assertGreater(nav.coords('profile')[0], profile[0])
        self.assertEqual(nav.bbox('mode1'), menu)
        nav.event_generate('<Leave>')
        self.assertEqual(nav.coords('portrait'), start)
        nav.choose(2)
        nav.choose(1)
        self.assertEqual(len(nav.find_withtag('flare')), 3)
        nav.toggle()
        self.assertFalse(nav.find_withtag('flare'))
        self.assertIsNone(nav.motion)
        stopped = nav.coords('portrait')
        nav.event_generate('<Motion>', x=30, y=80)
        self.assertEqual(nav.coords('portrait'), stopped)

    def test_live_portrait_stops_and_restores_static_art(self):
        nav = self.nav
        # setUp 的 update 可能已播放首帧。每次切到不同模式，确保从静态图开始。
        initial = nav.mode.get()
        for offset in range(1, 4):
            index = (initial + offset) % 3
            nav.choose(index)
            art = nav.art
            self.assertIsNone(art.live)
            static = nav.itemcget('portrait', 'image')
            art.animate(art.started + 1)
            live = nav.itemcget('portrait', 'image')
            self.assertNotEqual(live, static)
            art.animate(art.started + 2.1)
            self.assertEqual(nav.itemcget('portrait', 'image'), live)
            nav.toggle()
            self.assertIsNone(nav.water.animate_art)
            self.assertIsNone(art.live)
            self.assertEqual(nav.itemcget('portrait', 'image'), static)
            nav.toggle()

    def test_no_motion_and_focus_after_switch(self):
        nav, daily = self.nav, self.daily
        nav.goal.focus_set()
        self.root.update()
        nav.toggle()
        self.assertFalse(nav.animated)
        self.assertIsNone(nav.transition)
        self.assertIsNone(nav.water.job)
        nav.choose(1)
        self.assertEqual(nav.mode.get(), 1)
        self.assertIsNone(nav.motion)
        nav.goal.focus_set()
        nav.switch(1)
        self.root.update()
        # Windows may keep another application in the foreground. Check the
        # focus remembered for this toplevel, even while it is inactive.
        self.assertIs(self.root.focus_lastfor(), daily)
        self.assertFalse(daily.animated)
        self.assertIsNone(daily.water.job)
        self.assertIsNone(daily.transition)
        daily.totals['score'].set('250')
        self.assertAlmostEqual(float(daily.itemcget(daily.dial, 'extent')), -180, places=1)
        daily.totals['score'].set('abc')
        self.assertEqual(daily.itemcget(daily.score_label, 'text'), '—')
        daily.toggle()
        self.assertTrue(nav.animated)
        self.assertIsNotNone(daily.water.job)

    def test_switch_does_not_steal_child_focus_or_break_rapid_toggle(self):
        nav, daily = self.nav, self.daily
        nav.switch(1)
        self.root.update()
        self.assertIs(self.root.focus_lastfor(), daily)
        daily.switch(0)
        self.root.update()
        self.assertIs(self.root.focus_lastfor(), nav)

        nav.switch(1)
        entry = next(
            w for w in daily.form.winfo_children()[0].winfo_children() if isinstance(w, ttk.Entry)
        )
        entry.focus_set()
        self.root.update()
        self.assertIs(self.root.focus_lastfor(), entry)

        daily.switch(0)
        nav.switch(1)
        daily.switch(0)
        self.root.update()
        self.assertEqual(self.tabs.index('current'), 0)
        self.assertIs(self.root.focus_lastfor(), nav)

    def test_interrupt_navigation_and_score_animation(self):
        nav, daily = self.nav, self.daily
        for i in [1, 0, 2]:
            nav.choose(i)
        self.assertEqual(nav.mode.get(), 2)
        self.assertIn('键鼠输入', nav.status.get())
        self.assertIsNotNone(nav.motion)
        nav.switch(1)
        self.root.update()
        self.assertIsNone(nav.motion)
        self.assertIsNone(nav.water.job)
        daily.totals['score'].set('500')
        self.assertIsNotNone(daily.motion)
        daily.switch(0)
        self.root.update()
        self.assertIsNone(daily.motion)
        self.assertIsNone(daily.transition)
        self.assertIsNone(daily.water.job)
        self.assertIsNotNone(nav.water.job)
        self.assertEqual(nav.mode.get(), 2)

    def test_settings_and_tasks(self):
        nav = self.nav
        self.assertEqual(nav.modes, ('朝夕心愿', '星光追寻', '自动采集'))
        self.assertTrue(nav.plan.winfo_ismapped())
        nav.choose(1)
        self.root.update()
        self.assertTrue(nav.guide.winfo_ismapped())
        self.assertFalse(nav.start.winfo_ismapped())
        nav.toggle_settings()
        self.root.update()
        self.assertEqual(nav.start.cget('text'), '开始模拟')
        self.assertFalse(nav.goal.winfo_ismapped())
        nav.set_running(True)
        nav.choose(2)
        nav.toggle_settings()
        self.assertTrue(nav.settings)
        nav.set_running(False)
        nav.choose(2)
        self.assertFalse(nav.settings)
        self.assertEqual(nav.start.cget('text'), '开始采集')

    def test_stock_roundtrip(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from tasks.daily_plan import plan_daily

        sample = json.loads(Path('examples/daily_wishes.json').read_text(encoding='utf8'))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saved.json'
            for limit in (0, 1, None):
                data = sample if limit is None else dict(sample, stock_units=limit)
                self.daily.populate(data)
                with patch('tkinter.filedialog.asksaveasfilename', return_value=str(path)):
                    self.daily.save()
                self.daily.load(path)
                self.assertEqual(self.daily.read(), data)
                self.assertEqual(plan_daily(self.daily.read()), plan_daily(data))
