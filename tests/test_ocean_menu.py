"""桌面交互只使用本地 Tk，不连接游戏。"""

import tkinter as tk
import unittest
from tkinter import ttk

from console.daily import DailyPanel
from console.visual import Navigation, theme
from start_gui import MODES


class OceanMenuTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self.root.destroy)
        self.root.geometry('920x590')
        theme(self.root)
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill='both', expand=True)
        self.nav = Navigation(self.tabs, MODES)
        self.daily = DailyPanel(self.tabs)
        self.tabs.add(self.nav)
        self.tabs.add(self.daily)
        self.root.update()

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

    def test_no_motion_and_focus_after_switch(self):
        nav, daily = self.nav, self.daily
        nav.goal.focus_force()
        self.root.update()
        nav.toggle()
        self.assertFalse(nav.animated)
        self.assertIsNone(nav.transition)
        self.assertIsNone(nav.water.job)
        nav.choose(1)
        self.assertEqual(nav.mode.get(), 1)
        self.assertIsNone(nav.motion)
        nav.goal.focus_force()
        nav.switch(1)
        self.root.update()
        self.assertIs(self.root.focus_get(), daily)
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
