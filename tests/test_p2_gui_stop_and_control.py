"""Batch 4 P2-2 回归测试：start_gui 停机/轮询合批、console.control 并发原子写、console.data 有界扫描与 eyelids 偏移参数。"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from queue import SimpleQueue
import tempfile
from threading import Barrier, Event, Thread
import time
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image, ImageChops

from console import control as console_control
from console import data as console_data
from console.eyelids import blink, eye_bounds
from console.portrait import ART
import start_gui
from start_gui import DEMO, run_session

REPO_ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_IMPORTS = {'ok', 'pynput', 'PySide6', 'shiboken6', 'legacy'}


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


class TestP2GuiStopAndControl(unittest.TestCase):
    """P2-2 停机体验、并发指令信箱、遥测数据卫生与 eyelids 偏移回归测试。"""

    def test_ast_zero_forbidden_imports(self) -> None:
        targets = [
            REPO_ROOT / 'start_gui.py',
            REPO_ROOT / 'console' / 'control.py',
            REPO_ROOT / 'console' / 'data.py',
            REPO_ROOT / 'console' / 'eyelids.py',
            REPO_ROOT / 'tests' / 'test_p2_gui_stop_and_control.py',
        ]
        violations: list[str] = []
        for path in targets:
            hits = _collect_imports(path) & FORBIDDEN_IMPORTS
            if hits:
                violations.append(f'{path.relative_to(REPO_ROOT)}: {sorted(hits)}')
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')

    def test_run_session_early_stop_skips_start_collection(self) -> None:
        # 1. 启动前已设置 stop -> 直接返回 USER_STOP，不构造 AutonomousCollectorApp
        stop = Event()
        stop.set()
        messages: SimpleQueue = SimpleQueue()
        with patch.object(start_gui, 'AutonomousCollectorApp') as app_cls:
            run_session('starlight_pursuit=2', DEMO, False, stop, messages)
        app_cls.assert_not_called()
        emitted = list(iter(messages.get_nowait, None))
        self.assertEqual(len(emitted), 1)
        self.assertIn('USER_STOP', emitted[0])

        # 2. 在 AutonomousCollectorApp.__enter__() 初始化期间按下停止 -> 绝不调用 start_collection()
        stop2 = Event()
        messages2: SimpleQueue = SimpleQueue()
        fake_app = MagicMock()

        def _enter_and_cancel():
            stop2.set()
            return fake_app

        fake_app.__enter__.side_effect = _enter_and_cancel
        with patch.object(start_gui, 'AutonomousCollectorApp', return_value=fake_app):
            run_session('starlight_pursuit=2', DEMO, False, stop2, messages2)
        fake_app.start_collection.assert_not_called()
        fake_app.tick.assert_not_called()
        emitted2 = list(iter(messages2.get_nowait, None))
        self.assertTrue(any('USER_STOP' in m for m in emitted2))

    def test_gui_cancel_feedback_poll_coalescing_and_timer_cleanup(self) -> None:
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        try:
            root.attributes('-alpha', 0.0)
        except tk.TclError:
            pass
        destroyed = False

        def _cleanup():
            if not destroyed:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

        self.addCleanup(_cleanup)

        with patch('tkinter.Tk', return_value=root), patch.object(root, 'mainloop'):
            start_gui.main()

        tabs = root.winfo_children()[0]
        root.geometry('920x590')
        root.update()
        nav = tabs.nametowidget(tabs.select())

        with patch.object(start_gui, 'Thread') as worker:
            nav.toggle_settings()
            root.update()
            nav.start.invoke()
            stop, messages = worker.call_args.kwargs['args'][-2:]

            # 入队 25 条状态消息，单次 poll() 应合批为仅 1 次 status.set('msg-24')
            writes: list[str] = []
            trace_id = nav.status.trace_add('write', lambda *_: writes.append(nav.status.get()))
            for i in range(25):
                messages.put(f'msg-{i}')
            root.after(150, root.quit)
            root.mainloop()
            nav.status.trace_remove('write', trace_id)
            self.assertEqual(nav.status.get(), 'msg-24')
            self.assertEqual(writes, ['msg-24'], f'poll() 应合批队列更新而非逐条刷新: {writes}')

            # 点击停止：立刻设置 stop、禁用停止按钮并反馈“正在停止并释放按键…”
            self.assertTrue(nav.cancel.instate(['!disabled']))
            nav.cancel.invoke()
            self.assertTrue(stop.is_set())
            self.assertTrue(nav.cancel.instate(['disabled']))
            self.assertIn('正在停止', nav.status.get())

            # 销毁窗口时应通过 after_cancel 干净取消活跃的 poll 计时器
            with patch.object(root, 'after_cancel', wraps=root.after_cancel) as spy_cancel:
                root.destroy()
                destroyed = True
                self.assertGreaterEqual(spy_cancel.call_count, 1)

    def test_console_control_concurrent_writes_and_replace_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / 'nav_control_inbox.json'
            num_threads = 6
            per_thread = 15
            barrier = Barrier(num_threads)
            errors: list[Exception] = []

            def _worker(tid: int) -> None:
                try:
                    barrier.wait(timeout=5.0)
                    for i in range(per_thread):
                        if i % 3 == 0:
                            console_control.nav_start({'stardust': 2}, inbox_path=inbox)
                        elif i % 3 == 1:
                            console_control.nav_stop(reason=f'T{tid}_{i}', inbox_path=inbox)
                        else:
                            console_control.nav_emergency_stop(reason=f'E{tid}_{i}', inbox_path=inbox)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [Thread(target=_worker, args=(t,)) for t in range(num_threads)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=15.0)

            self.assertEqual(errors, [], f'并发写入出现异常: {errors}')
            raw = json.loads(inbox.read_text(encoding='utf-8'))
            cmds = raw['commands']
            self.assertEqual(len(cmds), num_threads * per_thread)
            self.assertEqual(len({c['id'] for c in cmds}), num_threads * per_thread)
            self.assertEqual(list(Path(tmp).glob('*.tmp')), [], '不应遗留任何临时文件')

            # os.replace 短暂触发 PermissionError 时应自动重试成功
            real_replace = os.replace
            attempts = {'n': 0}

            def _flaky_replace(src, dst):
                attempts['n'] += 1
                if attempts['n'] <= 2:
                    raise PermissionError('transient lock')
                return real_replace(src, dst)

            with patch.object(console_control.os, 'replace', side_effect=_flaky_replace), patch.object(
                console_control.time, 'sleep', return_value=None
            ):
                ok, _, entry = console_control.nav_stop('RETRY_OK', inbox_path=inbox)
            self.assertTrue(ok)
            self.assertEqual(attempts['n'], 3)
            self.assertEqual(entry['payload']['reason'], 'RETRY_OK')
            self.assertEqual(list(Path(tmp).glob('*.tmp')), [])

            # 持续失败时必须清理临时文件
            with patch.object(
                console_control.os, 'replace', side_effect=PermissionError('locked')
            ), patch.object(console_control.time, 'sleep', return_value=None):
                with self.assertRaises(PermissionError):
                    console_control.nav_stop('FAIL_CLEANUP', inbox_path=inbox)
            self.assertEqual(list(Path(tmp).glob('*.tmp')), [])

    def test_console_data_bounded_log_scan_and_nav_runtime_v1_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_logs = root / 'no_logs'
            self.assertIsNone(console_data._latest_file_bounded('route_', 'fault_snapshot.json', logs_dir=missing_logs))

            # 深度超过 max_depth 的嵌套文件不应被扫描，合法浅层文件应被正确命中
            logs_dir = root / 'logs'
            shallow = logs_dir / 'route_01' / 'run_a' / 'fault_snapshot.json'
            shallow.parent.mkdir(parents=True, exist_ok=True)
            shallow.write_text('{}', encoding='utf-8')
            deep = logs_dir / 'route_02' / 'a' / 'b' / 'c' / 'd' / 'fault_snapshot.json'
            deep.parent.mkdir(parents=True, exist_ok=True)
            deep.write_text('{}', encoding='utf-8')
            found = console_data._latest_file_bounded(
                'route_', 'fault_snapshot.json', logs_dir=logs_dir, max_depth=3
            )
            self.assertEqual(found, shallow)

            # 无界目录防护：仅保留 max_entries 上限
            huge_dir = root / 'huge_logs'
            for i in range(25):
                d = huge_dir / f'route_{i:03d}'
                d.mkdir(parents=True, exist_ok=True)
                (d / 'fault_snapshot.json').write_text('{}', encoding='utf-8')
            capped = console_data._latest_file_bounded(
                'route_', 'fault_snapshot.json', logs_dir=huge_dir, max_entries=5
            )
            self.assertTrue(capped is None or capped.name == 'fault_snapshot.json')

            # nav_runtime_v1 遥测字段完整对齐（含 assist_mode / turn_deg / turn_hint / target_distance / seed_stats）
            tele = root / 'nav_runtime_telemetry.json'
            tele.write_text(
                json.dumps(
                    {
                        'schema_version': 'nav_runtime_v1',
                        'updated_at': '2026-12-18T21:00:00',
                        'updated_ts': time.time() - 2.0,
                        'dry_run': False,
                        'window_found': True,
                        'state': 'NAVIGATING',
                        'collected_counts': {'starlight_pursuit': 1},
                        'target_counts': {'starlight_pursuit': 2},
                        'active_target_id': 'stoneville:starlight_pursuit:n1',
                        'pose': {'region_id': 'stoneville', 'x': 10.0, 'y': 20.0},
                        'confidence_level': 'HIGH',
                        'replan_count': 2,
                        'map_open_count': 0,
                        'recovery_count': 1,
                        'collections_succeeded': 1,
                        'collections_depleted': 0,
                        'collections_timeout': 0,
                        'discovered_nodes_count': 0,
                        'elapsed_sec': 12.5,
                        'exit_reason': '',
                        'assist_mode': True,
                        'turn_deg': -18.5,
                        'turn_hint': '左前方',
                        'target_distance': 24.3,
                        'seed_stats': {'active_region_id': 'stoneville', 'db_resource_nodes': 226},
                        'safety': {'is_stopped': False, 'stop_reason': None},
                    }
                ),
                encoding='utf-8',
            )
            status = console_data.autonomous_nav_status(telemetry_path=tele)
            self.assertTrue(status['available'])
            self.assertTrue(status['assist_mode'])
            self.assertAlmostEqual(status['turn_deg'], -18.5)
            self.assertEqual(status['turn_hint'], '左前方')
            self.assertAlmostEqual(status['target_distance'], 24.3)
            self.assertEqual(status['seed_stats']['active_region_id'], 'stoneville')

            # 容忍异常数值字段而不抛出 TypeError/ValueError
            bad_tele = root / 'bad_telemetry.json'
            bad_tele.write_text(
                json.dumps({'state': 'IDLE', 'replan_count': 'bad', 'elapsed_sec': 'nan-str', 'turn_deg': 'x'}),
                encoding='utf-8',
            )
            bad_status = console_data.autonomous_nav_status(telemetry_path=bad_tele)
            self.assertEqual(bad_status['replan_count'], 0)
            self.assertEqual(bad_status['elapsed_sec'], 0.0)
            self.assertIsNone(bad_status['turn_deg'])

    def test_eyelids_blink_2tuple_and_3tuple_offsets(self) -> None:
        with Image.open(ART / 'wishes.png') as src:
            full_img = src.convert('RGBA').resize((478, 699))

        ex1, ey1, ex2, ey2 = eye_bounds('wishes', full_img.width)
        box = (max(0, ex1), max(0, ey1), min(full_img.width, ex2), min(full_img.height, ey2))

        full_copy = full_img.copy()
        blink(full_copy, 'wishes', 1.0, offset=(0, 0))

        roi_copy = full_img.crop(box)
        blink(roi_copy, 'wishes', 1.0, offset=(box[0], box[1], full_img.width))

        diff = ImageChops.difference(full_copy.crop(box), roi_copy).getbbox(alpha_only=False)
        self.assertIsNone(diff, '3 元组 (ox, oy, full_width) ROI 绘制结果应与整图逐像素一致')

        with self.assertRaises(ValueError):
            blink(roi_copy, 'wishes', 1.0, offset=(0,))


if __name__ == '__main__':
    unittest.main()
