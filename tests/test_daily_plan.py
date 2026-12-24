import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tasks.daily_plan import plan_daily

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'daily_wishes.json'


class DailyPlanTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(EXAMPLE.read_text(encoding='utf-8'))
        self.wishes = self.data['wishes']

    def test_sweep_also_completes_energy(self):
        best = plan_daily(self.data)['best']
        self.assertEqual(best['steps'], ['扫荡 · 完成一次幻境挑战', '拍照'])
        self.assertEqual(best['score'], 500)
        self.assertEqual(best['energy_credit'], ['消耗活跃能量'])
        self.assertEqual(best['seconds_estimate'], 30)
        self.assertEqual(best['sweep_reserve'], 40)
        self.assertEqual(best['exchange_energy'], 40)
        self.assertEqual(best['leftover_energy'], 7)
        self.assertFalse(best['exchange_before_target'])

    def test_energy_credits_only_once_after_sweep_and_exchange(self):
        self.wishes[2]['energy'] = 65
        self.wishes[-1] = {'name': '累计消耗 20', 'kind': 'energy', 'energy': 20, 'points': 50}
        best = plan_daily(self.data)['best']
        self.assertEqual(best['score'], 550)
        self.assertEqual(best['seconds_estimate'], 60)
        self.assertTrue(best['exchange_before_target'])

    def test_no_reserve_for_unselected_sweep(self):
        self.data['score'] = 400
        best = plan_daily(self.data)['best']
        self.assertEqual(best['steps'], ['拍照'])
        self.assertEqual(best['sweep_reserve'], 0)
        self.assertEqual(best['exchange_units'], 8)

    def test_already_complete(self):
        self.data.update(score=500, energy=9)
        result = plan_daily(self.data)
        self.assertEqual(result['status'], 'already_complete')
        self.assertEqual(result['best']['steps'], [])
        self.assertEqual(result['best']['leftover_energy'], 9)

    def test_energy_rounding_and_insufficient_score(self):
        self.data['energy'] = 39
        result = plan_daily(self.data)
        self.assertEqual(result['status'], 'unreachable')
        self.assertIsNone(result['best'])
        self.assertEqual(result['max_score'], 400)
        self.wishes[2]['energy'] = 30
        best = plan_daily(self.data)['best']
        self.assertEqual(best['exchange_units'], 3)
        self.assertEqual(best['sweep_reserve'], 0)
        self.assertTrue(best['exchange_before_target'])

    def test_never_combine_two_sweeps(self):
        self.wishes[2:] = [{'name': f'挑战{i}', 'kind': 'sweep', 'points': 200,
                                'seconds': 10, 'energy': 20} for i in range(4)]
        self.assertEqual(plan_daily(self.data)['max_score'], 300)
        self.assertIsNone(plan_daily(self.data)['best'])

    def test_require_consistent_six_wishes(self):
        for change in [{'score': 0}, {'energy': True}, {'wishes': self.wishes[:-1]},
                       {'exchange_seconds': -1}, {'wishes': [self.wishes[0]] * 6}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_daily(self.data | change)
        for change in [{'kind': 'unknown'}, {'energy': 0}, {'seconds': False},
                       {'name': ''}, {'points': -1}, {'kind': 'done'}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                wishes = self.wishes.copy()
                wishes[1] = wishes[1] | change
                plan_daily(self.data | {'wishes': wishes})

    def test_cli_reports_json_and_rejects_partial_input(self):
        command = [sys.executable, str(ROOT / 'start_daily.py'), '--json']
        with tempfile.TemporaryDirectory() as tmp:
            output = subprocess.check_output(command + [str(EXAMPLE)], cwd=tmp)
            self.assertEqual(json.loads(output), plan_daily(self.data))
            invalid = Path(tmp) / 'invalid.json'
            invalid.write_text('{}')
            result = subprocess.run(command + [str(invalid)], check=False, capture_output=True, cwd=tmp)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(b'Traceback', result.stderr)


class DesktopTest(unittest.TestCase):
    def test_tabs_calculate_edit_and_round_trip(self):
        import tkinter as tk
        from tkinter import ttk

        from console.daily import DailyPanel
        from start_gui import main
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)

        def button(parent, text):
            for widget in parent.winfo_children():
                if isinstance(widget, ttk.Button) and widget.cget('text') == text:
                    return widget
                child = button(widget, text)
                if child is not None:
                    return child

        with (patch('tkinter.Tk', return_value=root), patch.object(root, 'mainloop'),
              patch('console.daily.DailyPanel', side_effect=lambda tabs: DailyPanel(tabs, draft_path=None))):
            main()
        tabs = root.winfo_children()[0]
        root.geometry('920x590')
        root.update()
        nav = tabs.nametowidget(tabs.select())

        def click(tag):
            x1, y1, x2, y2 = nav.bbox(tag)
            nav.event_generate('<Button-1>', x=(x1+x2)//2, y=(y1+y2)//2)
            nav.event_generate('<ButtonRelease-1>', x=(x1+x2)//2, y=(y1+y2)//2)
            root.update()

        self.assertEqual(nav.mode.get(), 0)
        click('mode1')
        self.assertEqual(nav.mode.get(), 1)
        click('mode2')
        self.assertIn('键鼠输入', nav.status.get())
        click('mode0')
        click('tab1')
        self.assertEqual(tabs.index('current'), 1)
        daily = tabs.nametowidget(tabs.select())
        self.assertIsNone(nav.motion)
        self.assertIsNone(nav.transition)
        self.assertFalse(nav.find_withtag('wipe'))
        self.assertTrue(daily.find_withtag('headline'))
        images = [item for item in daily.find_all() if daily.type(item) == 'image']
        self.assertEqual(len(images), 1)
        self.assertEqual(images, list(daily.find_withtag('frost')))
        self.assertLessEqual(daily.form.winfo_x() + daily.form.winfo_width(), daily.winfo_width())
        self.assertGreater(daily.report.winfo_height(), 1)
        from examples.build_flows import make

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'demo'
            make(folder, daily=True)
            with patch('tkinter.filedialog.askopenfilename', side_effect=[
                str(folder / 'profile.json'), str(folder / 'frames/000.png')
            ]):
                button(daily, '读截图').invoke()
            self.assertIn('预计 30 秒', daily.result.get())
            self.assertEqual(daily.read()['energy'], 87)

        button(daily, '载入示例').invoke()
        button(daily, '计算满奖方案').invoke()
        self.assertIn('预计 30 秒', daily.result.get())
        daily.totals['energy'].set('39')
        self.assertNotIn('预计 30 秒', daily.result.get())
        button(daily, '计算满奖方案').invoke()
        self.assertIn('最多可达 400 分', daily.result.get())
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / 'daily.json'
            with patch('tkinter.filedialog.asksaveasfilename', return_value=str(saved)):
                button(daily, '另存为').invoke()
            daily.load(EXAMPLE)
            with patch('tkinter.filedialog.askopenfilename', return_value=str(saved)):
                button(daily, '导入').invoke()
            self.assertEqual(daily.read()['energy'], 39)
        tabs.select(0)
        nav = tabs.nametowidget(tabs.select())
        with patch('start_gui.Thread') as worker:
            nav.toggle_settings()
            root.update()
            button(nav, '开始模拟').invoke()
            self.assertEqual(tabs.tab(1, 'state'), 'disabled')
            root.update()
            click('mode2')
            self.assertEqual(nav.mode.get(), 0)
            self.assertTrue(nav.goal.instate(['disabled']))
            self.assertTrue(button(nav, '停止').instate(['!disabled']))
            button(nav, '停止').invoke()
            stop, messages = worker.call_args.kwargs['args'][-2:]
            self.assertTrue(stop.is_set())
            messages.put(None)
            root.after(200, root.quit)
            root.mainloop()
            self.assertEqual(tabs.tab(1, 'state'), 'normal')
