"""Batch 3 P1-9 回归测试：Tide 防饿死退避与暂停钩子、立绘/毛玻璃缓存、缩放防抖与 F1-F3 动效互斥。"""
from __future__ import annotations

import ast
from pathlib import Path
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from PIL import Image, ImageTk

from console.daily import DailyPanel
from console.glass import backdrop
from console.portrait import ART, LOOKS
from console.puppet import Puppet
from console.tide import Tide
from console.visual import Navigation, theme
from start_gui import MODES

REPO_ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_IMPORTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _collect_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split('.')[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split('.')[0])
    return found


class TestP1GuiPerfPurity(unittest.TestCase):
    """AST 零禁用依赖门禁。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = [
            REPO_ROOT / 'console' / 'tide.py',
            REPO_ROOT / 'console' / 'portrait.py',
            REPO_ROOT / 'console' / 'puppet.py',
            REPO_ROOT / 'console' / 'eyelids.py',
            REPO_ROOT / 'console' / 'glass.py',
            REPO_ROOT / 'console' / 'visual.py',
            REPO_ROOT / 'start_gui.py',
            REPO_ROOT / 'tests' / 'test_p1_gui_perf_and_tide.py',
        ]
        violations: list[str] = []
        for path in targets:
            hits = _collect_imports(path) & FORBIDDEN_IMPORTS
            if hits:
                violations.append(f'{path.relative_to(REPO_ROOT)}: {sorted(hits)}')
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')


class TestP1GuiPerfAndTide(unittest.TestCase):
    """验证 Tide 计时器退避/暂停、立绘与毛玻璃缓存优化、缩放防抖与 F1-F3 动效防冲突。"""

    @classmethod
    def setUpClass(cls) -> None:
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
    def tearDownClass(cls) -> None:
        root = getattr(cls, 'root', None)
        if root is not None:
            try:
                root.destroy()
            except tk.TclError:
                pass
            cls.root = None

    def setUp(self) -> None:
        self.root = type(self).root
        self.root.animated = True
        self.root._ocean_focused = True
        self.root.geometry('920x590')
        self.root.update()
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill='both', expand=True)
        self.nav = Navigation(self.tabs, MODES)
        self.daily = DailyPanel(self.tabs, draft_path=None)
        self.tabs.add(self.nav)
        self.tabs.add(self.daily)
        self.root.update()

    def tearDown(self) -> None:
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

    def test_tide_adaptive_delay_and_no_livelock_under_slow_frames(self) -> None:
        # 快速帧保持 ~24 FPS，重负载慢帧保留 >= 16ms 让出并按帧耗退避（封顶 250ms）
        self.assertEqual(Tide._next_delay_ms(5.0), 37)
        self.assertGreaterEqual(Tide._next_delay_ms(30.0), Tide.MIN_IDLE_YIELD_MS)
        self.assertEqual(Tide._next_delay_ms(55.0), 55)
        self.assertEqual(Tide._next_delay_ms(500.0), Tide.MAX_BACKOFF_MS)

        # 注入 50ms 慢帧回调并执行 root.update()，绝不能因 5ms 计时器饿死进入活锁
        calls = 0

        def _slow_art(_now: float) -> None:
            nonlocal calls
            calls += 1
            time.sleep(0.05)

        self.nav.cancel_timer('transition')
        self.nav.water.animate_art = _slow_art
        self.nav.water.stop()
        t0 = time.perf_counter()
        self.nav.water.drift()
        self.root.update()
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0, f'慢帧下 root.update() 发生计时器活锁: {elapsed:.2f}s')
        self.assertGreaterEqual(calls, 1)
        self.assertIsNotNone(self.nav.water.job)

    def test_tide_pauses_and_resumes_on_focus_running_and_modal(self) -> None:
        nav = self.nav
        self.assertFalse(nav.animation_paused)
        self.assertIsNotNone(nav.water.job)

        # 1. 失焦暂停 / 获焦恢复
        self.root.event_generate('<FocusOut>')
        self.assertTrue(nav.animation_paused)
        self.assertIn('focus', nav._pause_reasons)
        self.assertIsNone(nav.water.job)

        self.root.event_generate('<FocusIn>')
        self.assertFalse(nav.animation_paused)
        self.assertNotIn('focus', nav._pause_reasons)
        self.assertIsNotNone(nav.water.job)

        # 2. 运行任务时暂停 / 结束恢复
        nav.set_running(True)
        self.root.update()
        self.assertIn('running', nav._pause_reasons)
        self.assertIsNone(nav.water.job)

        nav.set_running(False)
        self.root.update()
        self.assertNotIn('running', nav._pause_reasons)
        self.assertIsNotNone(nav.water.job)

        # 3. 打开模态标定中心时暂停 / 关闭恢复
        nav.toggle_settings()
        self.root.update()
        dialog = nav.open_calibration()
        self.assertIsNotNone(dialog)
        assert dialog is not None
        self.assertIn('modal', nav._pause_reasons)
        self.assertIsNone(nav.water.job)
        dialog.destroy()
        self.root.update()
        self.assertNotIn('modal', nav._pause_reasons)
        self.assertIsNotNone(nav.water.job)

    def test_focus_out_combobox_popdown_keyerror_neither_crashes_nor_pauses(self) -> None:
        nav = self.nav
        self.assertFalse(nav.animation_paused)
        self.assertIsNotNone(nav.water.job)

        callback_errors: list[BaseException] = []
        orig_report = self.root.report_callback_exception

        def _capture_exc(_exc_type, exc_val, _tb):
            callback_errors.append(exc_val)

        self.root.report_callback_exception = _capture_exc
        try:
            with patch.object(self.root, 'focus_displayof', side_effect=KeyError('popdown')):
                nav.goal.event_generate('<FocusOut>')
                self.root.event_generate('<FocusOut>')
                self.root.update()
            self.assertEqual(callback_errors, [], f'Combobox popdown FocusOut 不应抛出异常: {callback_errors}')
            self.assertFalse(nav.animation_paused)
            self.assertNotIn('focus', nav._pause_reasons)
            self.assertIsNotNone(nav.water.job)

            with patch.object(self.root, 'focus_displayof', side_effect=tk.TclError('invalid widget')):
                nav.goal.event_generate('<FocusOut>')
                self.root.update()
            self.assertEqual(callback_errors, [], f'TclError 不应穿透 FocusOut 回调: {callback_errors}')
            self.assertFalse(nav.animation_paused)
        finally:
            self.root.report_callback_exception = orig_report

    def test_portrait_single_photo_paste_rig_cache_puppet_roi_and_glass_cache(self) -> None:
        nav = self.nav
        ink_before = nav.itemcget('offset-ink', 'image')
        art = nav.art
        art.animate(art.started + 1.0)
        self.assertIsInstance(art.live, ImageTk.PhotoImage, '应仅保留单张人物 live PhotoImage，消除第二张全图 paste')
        self.assertEqual(nav.itemcget('offset-ink', 'image'), ink_before)

        # 切换模式应复用同缩放下的缓存 Puppet，不重复重建
        nav.choose(1)
        rig_1 = nav.art.rig
        nav.choose(2)
        nav.choose(1)
        self.assertIs(nav.art.rig, rig_1)
        self.assertGreaterEqual(len(nav.art.rigs), 3)

        # glass.backdrop() 相同尺寸参数命中缓存且尺寸精确
        g1 = backdrop(1160, 720, 0.75, False)
        g2 = backdrop(1160, 720, 0.75, False)
        self.assertIs(g1, g2)
        self.assertEqual(g1.size, (870, 540))

        # Puppet 眨眼 ROI 脏区在睁眼后干净复位
        name, width, top = LOOKS[0]
        with Image.open(ART / (name + '.png')) as src:
            size = (width, 664 - top)
            tex = src.resize(size, box=(0, 0, src.width, src.width * size[1] / width))
            rig = Puppet(name, tex, size)
        self.assertFalse(rig._roi_overlap)
        _ = rig.render(1.65)  # 闭眼峰值
        self.assertTrue(rig._eye_dirty)
        _ = rig.render(2.5)  # 睁眼恢复
        self.assertFalse(rig._eye_dirty)

    def test_resize_configure_debounce_coalesces_rapid_burst(self) -> None:
        nav = self.nav
        nav._last_resize_draw_ts = time.perf_counter()
        draw_calls = 0
        orig_draw = nav.draw

        def _counting_draw(size=None):
            nonlocal draw_calls
            draw_calls += 1
            return orig_draw(size)

        with patch.object(nav, 'draw', side_effect=_counting_draw), patch.object(
            nav, 'winfo_width', return_value=1040
        ), patch.object(nav, 'winfo_height', return_value=660):
            for _ in range(8):
                nav.on_configure()
            # 突发缩放期内不立即同步重绘，仅挂起 1 个 60ms 防抖回调
            self.assertEqual(draw_calls, 0)
            self.assertIsNotNone(nav.pending)
            self.root.after(120, self.root.quit)
            self.root.mainloop()
            self.assertEqual(draw_calls, 1)

    def test_f1_f3_from_daily_single_draw_no_animation_clash_and_dial_preserved(self) -> None:
        nav, daily = self.nav, self.daily
        nav.switch(1)
        self.root.update()
        self.assertEqual(self.tabs.index('current'), 1)

        # DailyPanel 缩放重绘应保持表盘积分弧度不归零
        daily.totals['score'].set('250')
        daily.toggle()  # 关动效立即到位
        self.assertAlmostEqual(float(daily.itemcget(daily.dial, 'extent')), -180.0, places=1)
        daily.toggle()  # 恢复动效
        self.root.geometry('1080x680')
        self.root.update()
        self.assertAlmostEqual(float(daily.itemcget(daily.dial, 'extent')), -180.0, places=1)

        # 从心愿规划页按 F3 (activate_mode(2))：先设模式再切页，单次 draw，不触发 slide 与 reveal 冲突
        with patch.object(nav, 'draw', wraps=nav.draw) as spy_draw, patch.object(
            nav, 'slide', wraps=nav.slide
        ) as spy_slide:
            nav.activate_mode(2)
            self.root.update()
            self.assertEqual(self.tabs.index('current'), 0)
            self.assertEqual(nav.mode.get(), 2)
            self.assertEqual(spy_draw.call_count, 1)
            spy_slide.assert_not_called()

        # 直接交替调用 reveal 与 slide 时必须互斥取消计时器
        nav.reveal()
        self.assertIsNotNone(nav.transition)
        self.assertIsNone(nav.motion)
        nav.slide(2, 0)
        self.assertIsNone(nav.transition)
        self.assertIsNotNone(nav.motion)
        nav.reveal()
        self.assertIsNotNone(nav.transition)
        self.assertIsNone(nav.motion)


if __name__ == '__main__':
    unittest.main()
