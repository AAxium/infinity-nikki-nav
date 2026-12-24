"""用真实 Tk 控件核对桌面命令，替换浏览器、文件选择和实机线程。"""

import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import start_gui
from console.daily import DailyPanel


class DesktopChoices(unittest.TestCase):
    def setUp(self):
        try:
            self.root = root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.attributes('-alpha', 0)
        with (patch('tkinter.Tk', return_value=root), patch.object(root, 'mainloop'),
              patch('console.daily.DailyPanel', side_effect=lambda tabs: DailyPanel(tabs, draft_path=None))):
            start_gui.main()
        tabs = root.winfo_children()[0]
        self.nav = tabs.nametowidget(tabs.select())
        root.geometry('920x590')
        root.update()
        self.nav.toggle()
        self.worker = self.enterContext(patch.object(start_gui, 'Thread'))

    def test_all_guides_only_open_local_browser_route(self):
        nav = self.nav
        nav.choose(1)
        with patch('webbrowser.open', return_value=True) as browser:
            for name in nav.area['values']:
                nav.area.set(name)
                nav.guide.invoke()
                url = urlsplit(browser.call_args.args[0])
                self.assertEqual(url.scheme, 'file')
                self.assertTrue(url.path.endswith('/routes/starlight_pursuit.html'))
                self.assertEqual(unquote(url.fragment), 'area=' + name)
                self.assertIn(name, nav.status.get())
                self.assertFalse(nav.running or nav.auto_pursuit.get())
        with patch('webbrowser.open', return_value=False):
            nav.guide.invoke()
            self.assertIn('无法打开手册', nav.status.get())
        self.worker.assert_not_called()

    def test_wish_shortcuts_show_the_example_or_resume_the_draft(self):
        nav = self.nav
        tabs = nav.tabs
        form = tabs.nametowidget(tabs.tabs()[1])
        form.rows[1]['name'].set('拍照练习')
        nav.example.invoke()
        self.root.update()
        self.assertEqual(tabs.index('current'), 1)
        self.assertEqual(form.itemcget('wish-title', 'text'), '示例心愿')
        form.switch(0)
        nav.plan.invoke()
        self.root.update()
        self.assertEqual(form.rows[1]['name'].get(), '拍照练习')
        self.assertEqual(form.itemcget('wish-title', 'text'), '今日心愿')
        self.worker.assert_not_called()

    def test_collection_result_explains_stops_and_keeps_raw_details(self):
        nav = self.nav
        nav.toggle_settings()
        snap = SimpleNamespace(state=start_gui.TaskState.ABORTED_SAFE, collected_counts={'a': 2},
                               target_counts={'a': 5}, exit_reason='NO_REACHABLE_TARGETS')
        with patch.object(start_gui, 'format_heartbeat_line', return_value='test debug line'):
            nav.status.set(start_gui.collection_progress(snap, trace_path='run.jsonl'))
        self.root.update()
        readout = nav.readout
        summary = readout.box.get('1.0', 'end-1c')
        self.assertIn('2/5', summary)
        self.assertIn('核对材料编号', summary)
        self.assertIn('run.jsonl', summary)
        self.assertNotIn('NO_REACHABLE_TARGETS', summary)
        self.assertTrue(readout.details.winfo_ismapped())
        readout.details.invoke()
        self.assertIn('test debug line\nNO_REACHABLE_TARGETS', readout.box.get('1.0', 'end-1c'))
        readout.details.invoke()
        self.assertEqual(readout.box.get('1.0', 'end-1c'), summary)
        nav.choose(1)
        self.root.update()
        self.assertFalse(readout.details.winfo_ismapped())

    def test_stop_feedback_survives_late_updates_and_keeps_the_last_result(self):
        nav = self.nav
        nav.toggle_settings()
        nav.start.invoke()
        self.root.update()
        messages = self.worker.call_args.kwargs['args'][-1]
        nav.cancel.invoke()
        messages.put('正在前往目标')
        self.root.after(160, self.root.quit)
        self.root.mainloop()
        self.assertIn('正在停止', nav.status.get())
        messages.put('已停止，轨迹文件 run.jsonl')
        self.root.after(160, self.root.quit)
        self.root.mainloop()
        messages.put(None)
        self.root.after(160, self.root.quit)
        self.root.mainloop()
        self.assertFalse(nav.running)
        self.assertEqual(nav.status.get(), '已停止，轨迹文件 run.jsonl')

    def test_live_commands_cannot_be_invoked_from_read_only_tab(self):
        nav = self.nav
        nav.choose(1)
        with patch('tkinter.filedialog.askopenfilename', return_value='local.json') as dialog:
            for button in (nav.pursue, nav.sections, nav.prepare):
                button.invoke()
            nav.trial_menu.invoke(0)
            dialog.assert_not_called()
            self.worker.assert_not_called()
            nav.pursuit_choices[1].invoke()
            nav.cave.invoke()
            self.worker.assert_not_called()
            nav.choose(2)
            nav.choose(1)
            self.assertFalse(nav.auto_pursuit.get())
            nav.pursuit_choices[1].invoke()
            nav.pursue.invoke()
        self.root.update()
        self.assertEqual(self.worker.call_args.kwargs['args'][0], 'local.json')
        self.assertEqual(self.worker.call_args.kwargs['args'][-1], 'route')
        self.assertEqual(nav.activity, 'route')
        self.assertTrue(nav.cancel.winfo_ismapped())
        nav.cancel.invoke()
        nav.draw()
        self.assertTrue(nav.cancel.instate(['disabled']))
        self.assertEqual(nav.itemcget('run-state', 'text'), '正在停止')
        self.assertTrue(self.worker.call_args.kwargs['args'][1].is_set())

    def test_collection_validation_does_not_start_worker(self):
        nav = self.nav
        nav.choose(2)
        with patch.object(start_gui, 'preflight_live_collection') as preflight:
            for material, amount, warning in (('', '2', '材料'), ('a,b', '1', '批量'),
                                               ('a', '0', '数量'), ('a', 'x', '数量')):
                nav.material.set(material)
                nav.quantity.set(amount)
                nav.start.invoke()
                self.assertIn(warning, nav.status.get())
            nav.batch_toggle.invoke()
            nav.goal.insert(0, 'a=2,b=')
            nav.start.invoke()
            self.assertIn('批量目标格式有误', nav.status.get())
            nav.goal.delete(0, 'end')
            nav.goal.insert(0, 'starlight_pursuit=2')
            nav.start.invoke()
            self.assertEqual(nav.mode.get(), 1)
            self.assertFalse(nav.auto_pursuit.get())
            preflight.assert_not_called()
            self.worker.assert_not_called()

    def test_assist_switch_is_visible_and_preserves_the_automatic_target(self):
        nav = self.nav
        nav.choose(2)
        nav.material.set('test_item')
        nav.quantity.set('4')
        nav.collection_choices[1].invoke()
        self.assertEqual(nav.goal_spec(), 'starlight_pursuit=4')
        nav.collection_choices[0].invoke()
        self.assertEqual(nav.goal_spec(), 'test_item=4')
        nav.batch_toggle.invoke()
        nav.goal.insert(0, 'a=1,b=2')
        with patch.object(start_gui, 'preflight_live_collection',
                          return_value=start_gui.LivePreflightResult(ok=True)) as preflight:
            nav.start.invoke()
        preflight.assert_called_once_with({'a': 1, 'b': 2}, assist_mode=False)
        self.assertEqual(self.worker.call_args.kwargs['args'][0], 'a=1,b=2')
        self.assertEqual(nav.activity, 'collect')
        self.assertTrue(nav.running)
        nav.cancel.invoke()


class MaterialChoices(unittest.TestCase):
    def test_local_list_deduplicates_materials_and_never_creates_a_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'missing.db'
            world = Path(tmp) / 'learned.json'
            self.assertEqual(start_gui.list_live_materials(db_path=db, learned_world_json=world), ())
            world.write_text(json.dumps({'region_id': 'test', 'resources': [
                {'node_id': name, 'material_type': name[0]} for name in ('y1', 'x2', 'y3')
            ]}), encoding='utf8')
            self.assertEqual(start_gui.list_live_materials(db_path=db, learned_world_json=world), ('x', 'y'))
            self.assertFalse(db.exists())
