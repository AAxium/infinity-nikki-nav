"""P2-1 回归测试：窗口缓存/单次 locate/快速黑帧校验、`--regions` 与多区域 WaypointGraph、统一 TaskState 契约。"""
from __future__ import annotations

import ast
import ctypes
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np
import psutil

from core.app import AppRuntimeConfig, AutonomousCollectorApp
import core.contracts as contracts_mod
from core.contracts import (
    FramePacket,
    ResourceNode,
    ResourceStatus,
    WorldCoord,
)
from core.input_ctrl.capture import CaptureError, Win32BitBltCapture, Win32GdiApi
from core.input_ctrl.window import GameWindowLocator, WindowInfo, WindowNotFoundError
from core.mapping.coords import CoordinateTransform
from core.mapping.region import RegionDescriptor, RegionRegistry, WorldBounds
from core.mapping.terrain import TerrainMap, TerrainType
from core.mapping.waypoints import WaypointGraph, WaypointNode
from core.planner.pipeline import DynamicPlanner
from core.planner.target_selector import CollectionGoal
from core.resource.manager import ResourceManager
from core.storage.db import NavDatabase
import core.task as task_mod
import core.task.state_machine as state_machine_mod
import start_flow
import start_nav

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_window_info(
    *,
    hwnd: int = 1001,
    pid: int = 4321,
    width: int = 1920,
    height: int = 1080,
    is_foreground: bool = True,
    is_minimized: bool = False,
) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        pid=pid,
        exe_name='X6Game-Win64-Shipping.exe',
        title='无限暖暖',
        class_name='UnrealWindow',
        client_rect=(0, 0, width, height),
        width=width,
        height=height,
        is_visible=not is_minimized,
        is_minimized=is_minimized,
        is_foreground=is_foreground,
    )


def _build_fake_gdi(pixel_bgr=(40, 120, 200)) -> Win32GdiApi:
    handle = [100]

    def _alloc(*_args):
        handle[0] += 1
        return handle[0]

    def get_di_bits(_mem_dc, _bmp, _start, lines, buf_ptr, _bmi_ptr, _usage):
        w = _bmi_ptr._obj.bmiHeader.biWidth
        h = abs(_bmi_ptr._obj.bmiHeader.biHeight)
        arr = np.ctypeslib.as_array(
            ctypes.cast(buf_ptr, ctypes.POINTER(ctypes.c_uint8)),
            shape=(h, w, 4),
        )
        arr[:, :, 0] = pixel_bgr[0]
        arr[:, :, 1] = pixel_bgr[1]
        arr[:, :, 2] = pixel_bgr[2]
        arr[:, :, 3] = 255
        return lines

    return Win32GdiApi(
        get_window_dc=_alloc,
        create_compatible_dc=_alloc,
        create_compatible_bitmap=_alloc,
        select_object=lambda _dc, _obj: 777,
        bit_blt=lambda *_args: 1,
        get_di_bits=get_di_bits,
        delete_object=lambda _obj: 1,
        delete_dc=lambda _dc: 1,
        release_dc=lambda _h, _dc: 1,
    )


class WindowLocatorCacheAndAccessDeniedTests(unittest.TestCase):
    def test_cached_hwnd_fast_path_single_process_check_and_fallback(self):
        state = {'alive': {101}, 'current_hwnd': 101, 'pid': 5001}

        def fake_enum(cb, extra):
            cb(999, extra)
            cb(state['current_hwnd'], extra)

        with (
            mock.patch('core.input_ctrl.window.win32gui') as wgui,
            mock.patch('core.input_ctrl.window.win32process') as wproc,
            mock.patch('core.input_ctrl.window.psutil.Process') as proc_cls,
        ):
            wgui.EnumWindows.side_effect = fake_enum
            wgui.IsWindow.side_effect = lambda h: h in state['alive']
            wgui.IsWindowVisible.return_value = True
            wgui.IsIconic.return_value = False
            wgui.GetClassName.side_effect = lambda h: 'UnrealWindow' if h in (101, 202) else 'Notepad'
            wgui.GetWindowText.side_effect = lambda h: '无限暖暖' if h in (101, 202) else '记事本'
            wgui.GetForegroundWindow.side_effect = lambda: state['current_hwnd']
            wgui.GetClientRect.return_value = (0, 0, 1920, 1080)
            wgui.ClientToScreen.return_value = (0, 0)
            wproc.GetWindowThreadProcessId.side_effect = lambda h: (1, state['pid'])
            proc_cls.return_value.name.return_value = 'X6Game-Win64-Shipping.exe'

            locator = GameWindowLocator(ensure_dpi_aware=False)

            # 首次定位：EnumWindows 1 次，psutil.Process().name() 仅调用 1 次（不再重复调用 2 次）
            info1 = locator.locate()
            self.assertEqual(info1.hwnd, 101)
            self.assertEqual(locator.cached_hwnd, 101)
            self.assertEqual(wgui.EnumWindows.call_count, 1)
            self.assertEqual(proc_cls.return_value.name.call_count, 1)
            self.assertEqual(locator.enum_scan_count, 1)
            self.assertEqual(locator.cache_hit_count, 0)

            # 二次/三次定位：命中缓存快速路径，不调用 EnumWindows，也不再查询 psutil.Process
            info2 = locator.locate()
            info3 = locator.locate()
            self.assertEqual(info2.hwnd, 101)
            self.assertEqual(info3.hwnd, 101)
            self.assertEqual(wgui.EnumWindows.call_count, 1)
            self.assertEqual(proc_cls.return_value.name.call_count, 1)
            self.assertEqual(locator.cache_hit_count, 2)

            # 窗口关闭重建为新 hwnd=202：IsWindow(101) 为 False -> 自动清缓存并回退 EnumWindows
            state['alive'] = {202}
            state['current_hwnd'] = 202
            state['pid'] = 6002
            info4 = locator.locate()
            self.assertEqual(info4.hwnd, 202)
            self.assertEqual(info4.pid, 6002)
            self.assertEqual(locator.cached_hwnd, 202)
            self.assertEqual(wgui.EnumWindows.call_count, 2)
            self.assertEqual(proc_cls.return_value.name.call_count, 2)

    def test_access_denied_is_recorded_distinctly(self):
        with (
            mock.patch('core.input_ctrl.window.win32gui') as wgui,
            mock.patch('core.input_ctrl.window.win32process') as wproc,
            mock.patch('core.input_ctrl.window.psutil.Process') as proc_cls,
        ):
            wgui.EnumWindows.side_effect = lambda cb, extra: cb(777, extra)
            wgui.IsWindowVisible.return_value = True
            wgui.IsIconic.return_value = False
            wgui.GetClassName.return_value = 'UnrealWindow'
            wgui.GetWindowText.return_value = '无限暖暖'
            wproc.GetWindowThreadProcessId.return_value = (1, 8888)
            proc_cls.return_value.name.side_effect = psutil.AccessDenied(pid=8888)

            locator = GameWindowLocator(ensure_dpi_aware=False)
            with self.assertRaises(WindowNotFoundError) as ctx:
                locator.locate()
            self.assertEqual(locator.access_denied_count, 1)
            self.assertEqual(locator.last_access_denied_pid, 8888)
            self.assertEqual(locator.access_denied_pids, (8888,))
            self.assertIn('权限受拒进程数=1', str(ctx.exception))


class CaptureAndSingleLocateTests(unittest.TestCase):
    def test_capture_accepts_window_info_and_skips_locate(self):
        locator = mock.Mock()
        win = _make_window_info(width=1280, height=720)
        cap = Win32BitBltCapture(locator=locator, gdi=_build_fake_gdi((35, 110, 210)))
        pkt = cap.capture(window_info=win)
        locator.locate.assert_not_called()
        self.assertEqual(pkt.raw_size, (1280, 720))
        self.assertEqual(pkt.norm_bgr.shape, (540, 960, 3))

    def test_fast_strided_black_frame_validation(self):
        cap = Win32BitBltCapture(locator=mock.Mock(), gdi=_build_fake_gdi((0, 0, 0)))
        black_1080p = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with self.assertRaises(CaptureError) as ctx:
            cap._validate_frame(black_1080p)
        self.assertEqual(ctx.exception.reason, 'black_frame')

        bright_1080p = np.full((1080, 1920, 3), 80, dtype=np.uint8)
        cap._validate_frame(bright_1080p)

    def test_start_flow_live_frame_calls_locate_once(self):
        win = _make_window_info(width=1920, height=1080, is_foreground=True)
        locator = mock.Mock()
        locator.locate.return_value = win
        cap = mock.Mock()
        cap.locator = locator
        pkt = FramePacket(
            frame_id=1,
            timestamp_monotonic=1.0,
            raw_bgr=np.full((1080, 1920, 3), 100, dtype=np.uint8),
            norm_bgr=np.full((540, 960, 3), 100, dtype=np.uint8),
            raw_size=(1920, 1080),
            client_rect=win.client_rect,
            is_foreground=True,
        )
        cap.capture.return_value = pkt
        guard = mock.Mock(is_stopped=False)
        guard.poll_once.return_value = False
        guard.is_action_allowed.return_value = True

        with mock.patch('start_flow.Win32KeyboardDriver'):
            live = start_flow.Live(cap, guard)
            locator.locate.reset_mock()
            frame = live.frame()
            self.assertEqual(frame.shape, (540, 960, 3))
            self.assertEqual(locator.locate.call_count, 1)
            cap.capture.assert_called_once_with(window_info=win)

    def test_app_live_tick_single_locate_and_skip_unfocused_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=ROOT / 'maps' / 'star_sea',
                maps_root=ROOT / 'maps',
                learned_world_json=None,
                region_id='star_sea',
                telemetry_path=Path(tmp) / 'telemetry.json',
                control_inbox_path=None,
                dry_run=False,
                assist_mode=True,
                enable_hotkey_monitor=False,
            )
            with AutonomousCollectorApp(cfg) as app:
                app.initialize()
                app.start_collection(target_counts={'stardust': 1}, now_ts=100.0, allow_teleport=False)

                fg_win = _make_window_info(width=1920, height=1080, is_foreground=True)
                bg_win = _make_window_info(width=1920, height=1080, is_foreground=False)
                fake_pkt = FramePacket(
                    frame_id=1,
                    timestamp_monotonic=1.0,
                    raw_bgr=np.full((1080, 1920, 3), 90, dtype=np.uint8),
                    norm_bgr=np.full((540, 960, 3), 90, dtype=np.uint8),
                    raw_size=(1920, 1080),
                    client_rect=fg_win.client_rect,
                    is_foreground=True,
                )
                app._window_locator = mock.Mock()
                app._capturer = mock.Mock()
                app._capturer.capture.return_value = fake_pkt

                # 1. 前台窗口：仅调用 1 次 locate()，并将 win 透传给 capture(window_info=win)
                app._window_locator.locate.return_value = fg_win
                app.tick(dt_sec=0.05, now_ts=100.1)
                self.assertEqual(app._window_locator.locate.call_count, 1)
                app._capturer.capture.assert_called_once_with(window_info=fg_win)

                # 2. 失焦窗口：仅调用 1 次 locate()，直接跳过 capture() 避免无效 1080p 抓帧/缩放
                app._window_locator.locate.reset_mock()
                app._capturer.capture.reset_mock()
                app._window_locator.locate.return_value = bg_win
                app.tick(dt_sec=0.05, now_ts=100.2)
                self.assertEqual(app._window_locator.locate.call_count, 1)
                app._capturer.capture.assert_not_called()


class MultiRegionWiringAndPlannerTests(unittest.TestCase):
    def test_parse_regions_spec_and_start_nav_wiring(self):
        self.assertEqual(
            start_nav.parse_regions_spec(' star_sea , wishfield , star_sea , '),
            ['star_sea', 'wishfield'],
        )
        captured_calls = {}

        orig_start = AutonomousCollectorApp.start_collection

        def spy_start(self_app, *args, **kwargs):
            captured_calls['allowed_regions'] = kwargs.get('allowed_regions')
            captured_calls['cfg_allowed_regions'] = self_app._config.allowed_regions
            return orig_start(self_app, *args, **kwargs)

        with (
            mock.patch.object(AutonomousCollectorApp, 'start_collection', autospec=True, side_effect=spy_start),
            mock.patch('sys.stdout', new_callable=io.StringIO),
        ):
            rc = start_nav.main(
                [
                    '--dry-run',
                    '--regions',
                    'star_sea,wishfield',
                    '--goal',
                    'stardust=1',
                    '--max-ticks',
                    '1',
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(captured_calls['allowed_regions'], {'star_sea', 'wishfield'})
        self.assertEqual(captured_calls['cfg_allowed_regions'], ('star_sea', 'wishfield'))

    def test_dynamic_planner_multi_region_waypoint_graphs(self):
        reg_a = RegionDescriptor(
            region_id='reg_a',
            name='RegA',
            base_map_path='',
            image_size=(200, 200),
            bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        reg_b = RegionDescriptor(
            region_id='reg_b',
            name='RegB',
            base_map_path='',
            image_size=(200, 200),
            bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        registry = RegionRegistry()
        registry.register_region(reg_a, set_active=True)
        registry.register_region(reg_b, set_active=False)

        tmaps = {
            'reg_a': TerrainMap.create_passable_default(reg_a, cell_size_world=10.0, default_terrain=TerrainType.ROAD),
            'reg_b': TerrainMap.create_passable_default(reg_b, cell_size_world=10.0, default_terrain=TerrainType.ROAD),
        }
        wg_a = WaypointGraph()
        wg_a.add_node(
            WaypointNode(
                waypoint_id='reg_a:tp1',
                name='TP_A',
                region_id='reg_a',
                coord=WorldCoord(region_id='reg_a', x=20.0, y=20.0),
            )
        )
        wg_b = WaypointGraph()
        wg_b.add_node(
            WaypointNode(
                waypoint_id='reg_b:tp1',
                name='TP_B',
                region_id='reg_b',
                coord=WorldCoord(region_id='reg_b', x=50.0, y=50.0),
            )
        )

        db = NavDatabase(':memory:')
        self.addCleanup(db.close)
        rm = ResourceManager(db)
        rm.upsert_node(
            ResourceNode(
                node_id='node_b1',
                material_type='stardust',
                coord=WorldCoord(region_id='reg_b', x=55.0, y=50.0),
                est_qty=2,
                status=ResourceStatus.AVAILABLE,
            ),
            now_ts=1.0,
        )

        planner = DynamicPlanner(
            region_registry=registry,
            terrain_maps=tmaps,
            waypoint_graphs={'reg_a': wg_a, 'reg_b': wg_b},
            resource_manager=rm,
            db=db,
        )
        self.assertIs(planner.get_waypoint_graph('reg_a'), wg_a)
        self.assertIs(planner.get_waypoint_graph('reg_b'), wg_b)
        self.assertIs(planner.get_pathfinder('reg_a')._waypoint_graph, wg_a)
        self.assertIs(planner.get_pathfinder('reg_b')._waypoint_graph, wg_b)

        # 跨区目标规划可识别 reg_b 的传送点
        res = planner.plan_next(
            player_coord=WorldCoord(region_id='reg_a', x=10.0, y=10.0),
            goal=CollectionGoal(
                target_counts={'stardust': 1},
                allowed_regions={'reg_a', 'reg_b'},
                allow_teleport=True,
            ),
            now_ts=2.0,
        )
        self.assertTrue(res.has_plan)
        self.assertIsNotNone(res.selected_target)
        self.assertEqual(res.selected_target.node_id, 'node_b1')
        self.assertEqual(res.selected_target.via_teleport_id, 'reg_b:tp1')

    def test_app_passes_all_region_waypoint_graphs_to_planner(self):
        cfg = AppRuntimeConfig(
            db_path=Path(':memory:'),
            map_dir=ROOT / 'maps' / 'star_sea',
            maps_root=ROOT / 'maps',
            learned_world_json=None,
            region_id='star_sea',
            telemetry_path=None,
            control_inbox_path=None,
            dry_run=True,
        )
        with AutonomousCollectorApp(cfg) as app:
            app.initialize()
            self.assertEqual(set(app._planner.waypoint_graphs.keys()), set(app._waypoint_graphs.keys()))
            for rid, wg in app._waypoint_graphs.items():
                self.assertIs(app._planner.get_waypoint_graph(rid), wg)


class UnifiedTaskStateAndAstTests(unittest.TestCase):
    def test_task_state_unified_identity_and_17_states(self):
        self.assertIs(contracts_mod.TaskState, state_machine_mod.TaskState)
        self.assertIs(contracts_mod.TaskState, task_mod.TaskState)
        self.assertEqual(len(contracts_mod.TaskState), 17)
        self.assertEqual(
            {s.value for s in contracts_mod.TaskState},
            {
                'IDLE',
                'PRECHECK_SAFETY',
                'LOCALIZING',
                'EVALUATING_QUOTA',
                'PLANNING_TARGET',
                'PREPARING_TELEPORT',
                'EXECUTING_TELEPORT',
                'NAVIGATING',
                'RECOVERING_STUCK',
                'RECOVERING_LOCALIZATION',
                'REPLANNING',
                'APPROACHING_COLLECTIBLE',
                'VERIFYING_PRESENCE',
                'INTERACTING_COLLECT',
                'CONFIRMING_COLLECTION',
                'COMPLETED',
                'ABORTED_SAFE',
            },
        )

    def test_zero_forbidden_imports_on_p2_1_files(self):
        files = [
            ROOT / 'core' / 'input_ctrl' / 'window.py',
            ROOT / 'core' / 'input_ctrl' / 'capture.py',
            ROOT / 'core' / 'app.py',
            ROOT / 'core' / 'planner' / 'pipeline.py',
            ROOT / 'core' / 'contracts.py',
            ROOT / 'core' / 'task' / 'state_machine.py',
            ROOT / 'start_nav.py',
            ROOT / 'start_flow.py',
            Path(__file__).resolve(),
        ]
        for path in files:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        self.assertNotIn(top, FORBIDDEN_IMPORTS, f'{path}: forbidden import {top}')
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split('.')[0]
                    self.assertNotIn(top, FORBIDDEN_IMPORTS, f'{path}: forbidden from-import {top}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
