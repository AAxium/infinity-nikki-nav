"""Batch 2 P1-3/P1-5/P1-6/P1-7 回归测试：存储锁与索引优化、触碰采集时序、桌面实机时钟/权限/点数/只读领航。"""
from __future__ import annotations

import ast
import ctypes
import json
from pathlib import Path
from queue import SimpleQueue
import sqlite3
import tempfile
from threading import Event
from typing import Any, List, Tuple
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
from PIL import Image

from core.contracts import ResourceNode, ResourceStatus, WorldCoord
from core.input_ctrl import (
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.resource import ResourceManager
from core.safety import SafetyGuard, VK_F12
from core.storage import NavDatabase
from core.task import (
    CollectionInteractor,
    CollectionOutcomeStatus,
    CollectorConfig,
    TaskState,
)
from core.vision import CollectibleDetector
import start_gui
from start_gui import (
    LivePreflightResult,
    MODES,
    build_arg_parser,
    preflight_live_collection,
    run_session,
    summarize_live_db_status,
)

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


class _KeySpy:
    def __init__(self) -> None:
        self.key_events: List[Tuple[int, bool]] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.key_events.append((int(inp.ki.wScan), bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)))
        return int(n_inputs)


def _write_region_map(maps_root: Path, region_id: str, rgb: tuple[int, int, int], *, accent: int = 0) -> Path:
    region_dir = maps_root / region_id
    region_dir.mkdir(parents=True, exist_ok=True)
    arr = np.zeros((48, 48, 3), dtype=np.uint8)
    arr[:, :] = rgb
    arr[4:12, 4:12] = ((rgb[0] + accent) % 256, (rgb[1] + 2 * accent) % 256, (rgb[2] + 3 * accent) % 256)
    Image.fromarray(arr, mode='RGB').save(region_dir / '_map-frame.png')
    manifest = {
        'region_id': region_id,
        'width': 48,
        'height': 48,
        'world_width': 48,
        'world_height': 48,
        'origin': [24.0, 24.0],
        'file': '_map-frame.png',
    }
    (region_dir / '_manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return region_dir


def _make_orb_frame() -> np.ndarray:
    frame = np.full((540, 960, 3), (75, 100, 80), dtype=np.uint8)
    cv2.circle(frame, (480, 300), 14, (220, 240, 255), -1)
    return frame


def _make_empty_frame() -> np.ndarray:
    return np.full((540, 960, 3), (75, 100, 80), dtype=np.uint8)


class TestP1PurityAst(unittest.TestCase):
    """AST 零禁用依赖门禁。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = [
            REPO_ROOT / 'core' / 'storage' / 'db.py',
            REPO_ROOT / 'core' / 'resource' / 'manager.py',
            REPO_ROOT / 'core' / 'task' / 'collector.py',
            REPO_ROOT / 'start_gui.py',
            REPO_ROOT / 'tests' / 'test_p1_storage_and_collector_fixes.py',
        ]
        violations: list[str] = []
        for path in targets:
            hits = _collect_imports(path) & FORBIDDEN_IMPORTS
            if hits:
                violations.append(f'{path.relative_to(REPO_ROOT)}: {sorted(hits)}')
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')


class TestP17StorageAndResourceManager(unittest.TestCase):
    """P1-7：索引、busy_timeout、零写锁冷却检查、空集合过滤、SQL bbox 去重与 source 升级。"""

    def test_indexes_query_plans_and_busy_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'nav.db'
            with NavDatabase(db_path, timeout_s=12.5) as db:
                conn = db._require_conn()
                busy = conn.execute('PRAGMA busy_timeout;').fetchone()[0]
                self.assertEqual(busy, 12500)

                indexes = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'resource_nodes'"
                    ).fetchall()
                }
                self.assertIn('idx_resource_nodes_reg_mat_xy', indexes)
                self.assertIn('idx_resource_nodes_cooldown', indexes)

                bbox_plan = ' '.join(
                    str(r[3])
                    for r in conn.execute(
                        "EXPLAIN QUERY PLAN SELECT * FROM resource_nodes "
                        "WHERE confidence >= 0 AND region_id = 'r1' AND material_type IN ('stardust') "
                        "AND x >= 0 AND x <= 10 AND y >= 0 AND y <= 10 ORDER BY node_id ASC"
                    ).fetchall()
                )
                self.assertIn('idx_resource_nodes_reg_mat_xy', bbox_plan)

                cd_plan = ' '.join(
                    str(r[3])
                    for r in conn.execute(
                        "EXPLAIN QUERY PLAN SELECT 1 FROM resource_nodes "
                        "WHERE status IN ('COLLECTED_COOLDOWN', 'UNAVAILABLE') "
                        "AND next_available_at IS NOT NULL AND next_available_at <= 100 LIMIT 1"
                    ).fetchall()
                )
                self.assertIn('idx_resource_nodes_cooldown', cd_plan)

            with NavDatabase(db_path, timeout_s=2.0) as db2:
                self.assertEqual(db2._require_conn().execute('PRAGMA busy_timeout;').fetchone()[0], 2000)

    def test_readonly_query_skips_write_lock_when_no_expired_cooldowns(self) -> None:
        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            rm.upsert_node(
                ResourceNode('n_avail', 'stardust', WorldCoord('r1', 10.0, 20.0)),
                now_ts=100.0,
            )
            rm.upsert_node(
                ResourceNode('n_cd', 'stardust', WorldCoord('r1', 30.0, 40.0), respawn_seconds=500.0),
                now_ts=100.0,
            )
            rm.upsert_node(
                ResourceNode('n_unavail', 'stardust', WorldCoord('r1', 50.0, 60.0)),
                now_ts=100.0,
            )
            rm.mark_collected('n_cd', actual_yield=1, now_ts=100.0, respawn_seconds=500.0)
            rm.mark_unavailable('n_unavail', reason='busy', now_ts=100.0, retry_after_sec=300.0)

            traced_sql: list[str] = []
            db._require_conn().set_trace_callback(traced_sql.append)

            # 未到期时只读查询不得触发 BEGIN IMMEDIATE 写锁
            found = rm.query_available_nodes(region_id='r1', now_ts=200.0)
            self.assertEqual([n.node_id for n in found], ['n_avail'])
            begins = [s for s in traced_sql if 'BEGIN IMMEDIATE' in s.upper()]
            self.assertEqual(begins, [], f'0 条到期冷却时不应获取写锁: {traced_sql}')

            # UNAVAILABLE 到期（400s）-> 触发 1 次写事务恢复
            traced_sql.clear()
            found_400 = rm.query_available_nodes(region_id='r1', now_ts=405.0)
            self.assertEqual({n.node_id for n in found_400}, {'n_avail', 'n_unavail'})
            self.assertEqual(len([s for s in traced_sql if 'BEGIN IMMEDIATE' in s.upper()]), 1)

            # 再次查询（尚无新到期）-> 回到 0 写锁
            traced_sql.clear()
            rm.query_available_nodes(region_id='r1', now_ts=410.0)
            self.assertEqual([s for s in traced_sql if 'BEGIN IMMEDIATE' in s.upper()], [])

            # COLLECTED_COOLDOWN 到期（600s）-> 触发 1 次写事务恢复
            traced_sql.clear()
            found_600 = rm.query_available_nodes(region_id='r1', now_ts=605.0)
            self.assertEqual({n.node_id for n in found_600}, {'n_avail', 'n_unavail', 'n_cd'})
            self.assertEqual(len([s for s in traced_sql if 'BEGIN IMMEDIATE' in s.upper()]), 1)

    def test_empty_filters_return_empty_and_bbox_sql_filtering(self) -> None:
        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            rm.upsert_node(ResourceNode('a', 'stardust', WorldCoord('r1', 0.0, 0.0)), now_ts=1.0)
            rm.upsert_node(ResourceNode('b', 'blossoms', WorldCoord('r1', 5.0, 5.0)), now_ts=1.0)
            rm.upsert_node(ResourceNode('c', 'stardust', WorldCoord('r1', 50.0, 50.0)), now_ts=1.0)

            self.assertEqual(db.query_resource_nodes(material_types=[]), [])
            self.assertEqual(db.query_resource_nodes(material_types=()), [])
            self.assertEqual(db.query_resource_nodes(statuses=[]), [])
            self.assertEqual(rm.query_nodes(material_types=[], now_ts=2.0), [])
            self.assertEqual(rm.query_nodes(statuses=[], now_ts=2.0), [])

            # None 仍表示不过滤
            self.assertEqual(len(db.query_resource_nodes(material_types=None, statuses=None)), 3)

            # SQL bbox 过滤
            boxed = db.query_resource_nodes(region_id='r1', min_x=-1.0, max_x=6.0, min_y=-1.0, max_y=6.0)
            self.assertEqual([r['node_id'] for r in boxed], ['a', 'b'])

    def test_report_discovered_node_uses_sql_bbox_and_upgrades_source(self) -> None:
        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            for i in range(40):
                rm.report_discovered_node(
                    material_type='starlight_pursuit',
                    coord=WorldCoord('stoneville', float(i * 20), float(i * 15)),
                    confidence=0.65,
                    merge_radius=3.0,
                    source='video_open_world_sighting',
                    now_ts=100.0 + i,
                )

            with patch.object(db, 'query_resource_nodes', wraps=db.query_resource_nodes) as spy_query:
                merged = rm.report_discovered_node(
                    material_type='starlight_pursuit',
                    coord=WorldCoord('stoneville', 1.0, 0.5),
                    confidence=0.88,
                    merge_radius=3.0,
                    source='video_open_world_contact_pickup',
                    now_ts=200.0,
                )
                spy_query.assert_called_once()
                kwargs = spy_query.call_args.kwargs
                self.assertEqual(kwargs['min_x'], -2.0)
                self.assertEqual(kwargs['max_x'], 4.0)
                self.assertEqual(kwargs['min_y'], -2.5)
                self.assertEqual(kwargs['max_y'], 3.5)

            self.assertEqual(merged.source, 'video_open_world_contact_pickup')
            self.assertEqual(merged.metadata.get('source'), 'video_open_world_contact_pickup')
            reloaded = rm.get_node(merged.node_id)
            assert reloaded is not None
            self.assertEqual(reloaded.source, 'video_open_world_contact_pickup')

            # 低优先级回流观测不得把已确认拾取来源降级
            after_low = rm.report_discovered_node(
                material_type='starlight_pursuit',
                coord=WorldCoord('stoneville', 1.1, 0.6),
                confidence=0.95,
                merge_radius=3.0,
                source='video_open_world_sighting',
                now_ts=205.0,
            )
            self.assertEqual(after_low.node_id, merged.node_id)
            self.assertEqual(after_low.source, 'video_open_world_contact_pickup')


class TestP16CollectorContactTimingAndRelease(unittest.TestCase):
    """P1-6：assist_mode 耗时窗口超时与非 assist 触碰采集不提前松键。"""

    def _build_collector(self, db: NavDatabase, spy: _KeySpy, *, assist_timeout: float = 10.0):
        rm = ResourceManager(db)
        det = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        guard = SafetyGuard(emergency_vks=(VK_F12,), key_state_fn=lambda _: 0, watch_signal_file=False)
        kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
        ms = Win32MouseDriver(send_input_fn=spy, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms)
        col = CollectionInteractor(
            detector=det,
            executor=exe,
            resource_manager=rm,
            db=db,
            config=CollectorConfig(
                contact_materials=('starlight_pursuit',),
                assist_contact_timeout_sec=assist_timeout,
            ),
        )
        return col, rm, kb

    def test_assist_mode_uses_elapsed_time_instead_of_12_frame_cap(self) -> None:
        spy = _KeySpy()
        orb = _make_orb_frame()
        empty = _make_empty_frame()
        with NavDatabase(':memory:') as db:
            col, rm, _ = self._build_collector(db, spy, assist_timeout=10.0)
            rm.upsert_node(
                ResourceNode('n1', 'starlight_pursuit', WorldCoord('stoneville', 10.0, 10.0)),
                now_ts=1.0,
            )
            rm.upsert_node(
                ResourceNode('n2', 'starlight_pursuit', WorldCoord('stoneville', 30.0, 10.0)),
                now_ts=1.0,
            )

            # 25 帧（2.4s < 10.0s）远超旧 12 帧上限，必须保持等待而不是误标 CONTACT_UNCONFIRMED
            for i in range(25):
                r = col.step(
                    'n1', 'starlight_pursuit', orb,
                    now_ts=10.0 + i * 0.1, distance_to_target=1.5, assist_mode=True,
                )
                self.assertEqual(r.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
                self.assertEqual(r.message, 'contact_approaching')
            # 玩家触碰吸收 -> SUCCESS，全程零键鼠事件
            r_done = col.step(
                'n1', 'starlight_pursuit', empty,
                now_ts=12.6, distance_to_target=0.8, assist_mode=True,
            )
            self.assertEqual(r_done.status, CollectionOutcomeStatus.SUCCESS)
            self.assertEqual(rm.get_node('n1').status, ResourceStatus.COLLECTED_COOLDOWN)
            self.assertEqual(spy.key_events, [])

            # 超过 assist_contact_timeout_sec=10.0s 后才触发 INTERACTION_TIMEOUT
            r_first = col.step('n2', 'starlight_pursuit', orb, now_ts=100.0, distance_to_target=1.5, assist_mode=True)
            self.assertEqual(r_first.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
            r_mid = col.step('n2', 'starlight_pursuit', orb, now_ts=109.5, distance_to_target=1.5, assist_mode=True)
            self.assertEqual(r_mid.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
            r_to = col.step('n2', 'starlight_pursuit', orb, now_ts=110.0, distance_to_target=1.5, assist_mode=True)
            self.assertEqual(r_to.status, CollectionOutcomeStatus.INTERACTION_TIMEOUT)
            self.assertEqual(rm.get_node('n2').status, ResourceStatus.UNAVAILABLE)
            self.assertEqual(spy.key_events, [])

    def test_non_assist_contact_keeps_movement_key_until_absorption_complete(self) -> None:
        spy = _KeySpy()
        orb = _make_orb_frame()
        empty = _make_empty_frame()
        with NavDatabase(':memory:') as db:
            col, rm, kb = self._build_collector(db, spy)
            rm.upsert_node(
                ResourceNode('c1', 'starlight_pursuit', WorldCoord('stoneville', 10.0, 10.0)),
                now_ts=1.0,
            )
            kb.key_down('W')
            self.assertIn('W', kb.pressed_keys)

            # 逼近吸收中不得提前 release_all() 阻断角色跑进光球
            r1 = col.step('c1', 'starlight_pursuit', orb, now_ts=10.0, distance_to_target=2.0, assist_mode=False)
            self.assertEqual(r1.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
            self.assertIn('W', kb.pressed_keys, '触碰采集逼近阶段不应提前松开 W 键')

            # 吸收确认完成后释放按键
            r2 = col.step('c1', 'starlight_pursuit', empty, now_ts=10.2, distance_to_target=0.5, assist_mode=False)
            self.assertEqual(r2.status, CollectionOutcomeStatus.SUCCESS)
            self.assertEqual(kb.pressed_keys, set())

            # 按键模式（stardust）仍须先松开移动键再静止交互
            rm.upsert_node(
                ResourceNode('k1', 'stardust', WorldCoord('stoneville', 20.0, 10.0)),
                now_ts=1.0,
            )
            kb.key_down('W')
            self.assertIn('W', kb.pressed_keys)
            col.step('k1', 'stardust', empty, now_ts=20.0, assist_mode=False)
            self.assertEqual(kb.pressed_keys, set(), '普通按键采集前必须先释放移动键')


class TestP1GuiLiveClockAdminCountsAndAssist(unittest.TestCase):
    """P1-3/P1-5/P1-6：start_gui.py 实机单调时钟、非管理员提示、库内点数汇总与只读领航模式。"""

    def test_preflight_surfaces_region_material_counts_and_admin_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maps_root = root / 'maps'
            _write_region_map(maps_root, 'stoneville', (120, 90, 40), accent=23)
            _write_region_map(maps_root, 'firework_isles', (40, 120, 160), accent=41)

            db_path = root / 'nav.db'
            with NavDatabase(db_path) as db:
                rm = ResourceManager(db)
                for i in range(5):
                    rm.upsert_node(
                        ResourceNode(f'st_{i}', 'starlight_pursuit', WorldCoord('stoneville', float(i), 0.0)),
                        now_ts=1.0,
                    )
                for i in range(3):
                    rm.upsert_node(
                        ResourceNode(f'fi_{i}', 'starlight_pursuit', WorldCoord('firework_isles', float(i), 0.0)),
                        now_ts=1.0,
                    )

            with patch.object(start_gui, 'is_windows_admin', return_value=False):
                live_res = preflight_live_collection(
                    {'stardust': 2},
                    db_path=db_path,
                    learned_world_json=None,
                    maps_root=maps_root,
                    assist_mode=False,
                )
                self.assertTrue(live_res.ok)
                self.assertEqual(live_res.region_counts, (('stoneville', 5), ('firework_isles', 3)))
                self.assertEqual(live_res.material_counts, (('starlight_pursuit', 8),))
                self.assertFalse(live_res.is_admin)
                self.assertIn('UIPI', live_res.admin_warning)
                self.assertIn('UIPI', live_res.message)
                self.assertIn('starlight_pursuit=8', live_res.message)
                self.assertIn('只读领航', live_res.message)

                # 只读领航模式不报 UIPI 拦截警告也不被非管理员阻塞
                assist_res = preflight_live_collection(
                    {'starlight_pursuit': 2},
                    db_path=db_path,
                    learned_world_json=None,
                    maps_root=maps_root,
                    assist_mode=True,
                )
                self.assertTrue(assist_res.ok)
                self.assertTrue(assist_res.assist_mode)
                self.assertEqual(assist_res.admin_warning, '')
                self.assertNotIn('UIPI', assist_res.message)
                self.assertEqual(assist_res.matching_material_nodes, 5)

            summary = summarize_live_db_status(db_path=db_path, learned_world_json=None)
            self.assertIn('starlight_pursuit=8', summary)
            self.assertIn('stoneville:5', summary)

    def test_run_session_live_monotonic_dt_and_deadline_compensated_wait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maps_root = root / 'maps'
            _write_region_map(maps_root, 'stoneville', (120, 90, 40), accent=23)
            db_path = root / 'nav.db'
            with NavDatabase(db_path) as db:
                ResourceManager(db).upsert_node(
                    ResourceNode('st_1', 'starlight_pursuit', WorldCoord('stoneville', 5.0, 5.0)),
                    now_ts=1.0,
                )

            snaps = [
                MagicMock(state=TaskState.NAVIGATING, exit_reason=''),
                MagicMock(state=TaskState.NAVIGATING, exit_reason=''),
                MagicMock(state=TaskState.COMPLETED, exit_reason='goal_completed'),
            ]
            tick_dts: list[float] = []
            wait_calls: list[float] = []

            class _FakeStop:
                def is_set(self) -> bool:
                    return False

                def wait(self, timeout: float) -> bool:
                    wait_calls.append(timeout)
                    return False

            fake_app = MagicMock()
            fake_app.__enter__.return_value = fake_app
            fake_app.has_game_window.return_value = True
            fake_app.trace_file_path = None
            fake_app.start_collection.return_value = snaps[0]

            def _fake_tick(*, dt_sec: float):
                tick_dts.append(dt_sec)
                return snaps[len(tick_dts)]

            fake_app.tick.side_effect = _fake_tick

            # 单调时钟序列：
            # init=100.00
            # tick1 start=100.01 (first tick uses 0.1), end=100.07 (elapsed=0.06 -> wait 0.04)
            # tick2 start=100.11 (actual_dt=0.10), end=100.26 (elapsed=0.15 >= 0.10 -> 跳过 wait)
            mono_values = iter([100.00, 100.01, 100.07, 100.11, 100.26])
            messages: SimpleQueue = SimpleQueue()

            with patch.object(start_gui.sys, 'platform', 'win32'), patch.object(
                start_gui, 'AutonomousCollectorApp', return_value=fake_app
            ) as app_cls, patch.object(
                start_gui.time, 'monotonic', side_effect=lambda: next(mono_values)
            ), patch.object(start_gui, 'format_heartbeat_line', return_value='hb'):
                run_session(
                    'starlight_pursuit=2',
                    MODES[2],
                    False,
                    _FakeStop(),
                    messages,
                    db_path=db_path,
                    learned_world_json=None,
                    maps_root=maps_root,
                    assist_mode=True,
                )

            cfg = app_cls.call_args.args[0]
            self.assertTrue(cfg.assist_mode)
            self.assertEqual(len(tick_dts), 2)
            self.assertAlmostEqual(tick_dts[0], 0.1, places=4)
            self.assertAlmostEqual(tick_dts[1], 0.1, places=4)
            self.assertEqual(len(wait_calls), 1, '超时帧不应再额外 sleep')
            self.assertAlmostEqual(wait_calls[0], 0.04, places=4)

    def test_cli_flag_and_gui_assist_mode_allows_starlight_pursuit_launch(self) -> None:
        self.assertTrue(build_arg_parser().parse_args(['--assist-mode']).assist_mode)
        self.assertFalse(build_arg_parser().parse_args([]).assist_mode)

        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        try:
            root.attributes('-alpha', 0.0)
        except tk.TclError:
            pass
        self.addCleanup(root.destroy)

        with patch('tkinter.Tk', return_value=root), patch.object(root, 'mainloop'):
            start_gui.main(assist_mode=True)

        tabs = root.winfo_children()[0]
        root.geometry('920x590')
        root.update()
        nav = tabs.nametowidget(tabs.select())
        self.assertTrue(nav.assist_mode.get())
        self.assertEqual(nav.mode.get(), 2)
        self.assertEqual(nav.material.get(), 'starlight_pursuit')
        self.assertEqual(nav.start.cget('text'), '开始领航')
        self.assertEqual(nav.quantity.get(), '2')

        ok_preflight = LivePreflightResult(
            ok=True,
            region_id='stoneville',
            map_dir=Path('maps/stoneville'),
            source='db',
            total_nodes=226,
            region_nodes=107,
            matching_material_nodes=107,
            message='只读领航自检通过：区域 stoneville',
            assist_mode=True,
        )
        with patch.object(start_gui, 'preflight_live_collection', return_value=ok_preflight) as pf_mock, patch.object(
            start_gui, 'Thread'
        ) as worker:
            nav.start.invoke()
            pf_mock.assert_called_once_with({'starlight_pursuit': 2}, assist_mode=True)
            worker.assert_called_once()
            self.assertEqual(worker.call_args.kwargs['kwargs'], {'assist_mode': True})
            stop, messages = worker.call_args.kwargs['args'][-2:]
            stop.set()
            messages.put(None)
            root.after(200, root.quit)
            root.mainloop()
            self.assertFalse(nav.running)


if __name__ == '__main__':
    unittest.main()
