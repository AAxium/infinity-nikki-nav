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

    def test_region_buttons_follow_run_lock(self):
        nav = self.nav
        opened = []
        self.assertEqual(list(nav.anchors), ['wishfield', 'itzaland', 'sisia'])
        for key, button in nav.anchors.items():
            button.configure(command=lambda region=key: opened.append(region))
        nav.set_running(True)
        for button in nav.anchors.values():
            button.invoke()
        self.assertEqual(opened, [])
        nav.set_running(False)
        for button in nav.anchors.values():
            button.invoke()
        self.assertEqual(opened, list(nav.anchors))
