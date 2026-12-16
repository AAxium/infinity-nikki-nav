"""P0-5 / P0-8 桌面实机启动自检与零禁用依赖单元测试。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from queue import SimpleQueue
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image

from core.storage import NavDatabase
import start_gui
from start_gui import (
    DEMO,
    LivePreflightResult,
    MODES,
    preflight_live_collection,
    run_session,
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


def _seed_db(db_path: Path, rows: list[tuple[str, str, str]]) -> None:
    db = NavDatabase(db_path)
    db.close()
    conn = sqlite3.connect(str(db_path))
    try:
        for idx, (node_id, region_id, material_type) in enumerate(rows):
            conn.execute(
                'INSERT INTO resource_nodes (node_id, material_type, region_id, x, y) VALUES (?, ?, ?, ?, ?)',
                (node_id, material_type, region_id, float(idx * 5), float(idx * 3)),
            )
        conn.commit()
    finally:
        conn.close()


class TestP0GuiPreflight(unittest.TestCase):
    """验证 start_gui.py 实机自检逻辑、非占位区域自动选择与零禁用依赖。"""

    def test_ast_zero_forbidden_imports(self) -> None:
        targets = [
            REPO_ROOT / 'start_gui.py',
            REPO_ROOT / 'tests' / 'test_ocean_menu.py',
            REPO_ROOT / 'tests' / 'test_p0_gui_preflight.py',
        ]
        violations: list[str] = []
        for path in targets:
            hits = _collect_imports(path) & FORBIDDEN_IMPORTS
            if hits:
                violations.append(f'{path.relative_to(REPO_ROOT)}: {sorted(hits)}')
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')

    def test_preflight_blocks_missing_db_and_json_without_creating_empty_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_db = root / 'data' / 'nav.db'
            missing_json = root / 'data' / 'learned_world.json'
            maps_root = root / 'maps'
            _write_region_map(maps_root, 'stoneville', (40, 80, 120), accent=11)

            result = preflight_live_collection(
                {'stardust': 2},
                db_path=missing_db,
                learned_world_json=missing_json,
                maps_root=maps_root,
            )
            self.assertFalse(result.ok)
            self.assertIn('未检测到实机资源库', result.message)
            self.assertFalse(missing_db.exists(), '自检失败绝不能静默创建空 nav.db')

            messages: SimpleQueue = SimpleQueue()
            with patch.object(start_gui.sys, 'platform', 'win32'), patch.object(
                start_gui, 'AutonomousCollectorApp'
            ) as app_cls:
                run_session(
                    'stardust=2',
                    MODES[2],
                    False,
                    Event(),
                    messages,
                    db_path=missing_db,
                    learned_world_json=missing_json,
                    maps_root=maps_root,
                )
            app_cls.assert_not_called()
            self.assertFalse(missing_db.exists(), 'run_session 预检失败时绝不能创建空 nav.db')
            emitted = list(iter(messages.get_nowait, None))
            self.assertEqual(len(emitted), 1)
            self.assertIn('未检测到实机资源库', emitted[0])

    def test_preflight_blocks_empty_db_and_corrupt_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maps_root = root / 'maps'
            _write_region_map(maps_root, 'stoneville', (40, 80, 120), accent=11)

            empty_db = root / 'empty.db'
            NavDatabase(empty_db).close()
            empty_res = preflight_live_collection(
                {'stardust': 2},
                db_path=empty_db,
                learned_world_json=root / 'missing.json',
                maps_root=maps_root,
            )
            self.assertFalse(empty_res.ok)
            self.assertIn('0 个节点', empty_res.message)

            corrupt_db = root / 'corrupt.db'
            corrupt_db.write_bytes(b'not-a-valid-sqlite-database')
            corrupt_res = preflight_live_collection(
                {'stardust': 2},
                db_path=corrupt_db,
                learned_world_json=root / 'missing.json',
                maps_root=maps_root,
            )
            self.assertFalse(corrupt_res.ok)
            self.assertIn('无法读取', corrupt_res.message)

    def test_preflight_skips_wishfield_placeholder_and_picks_valid_region(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maps_root = root / 'maps'
            # star_sea 与 wishfield 底图字节相同 -> wishfield 被 resolve_region_dir 视为占位重复底图
            star_dir = _write_region_map(maps_root, 'star_sea', (20, 30, 180), accent=5)
            wish_dir = _write_region_map(maps_root, 'wishfield', (20, 30, 180), accent=5)
            (wish_dir / '_map-frame.png').write_bytes((star_dir / '_map-frame.png').read_bytes())
            _write_region_map(maps_root, 'stoneville', (120, 90, 40), accent=23)
            _write_region_map(maps_root, 'breezy_meadow', (50, 150, 70), accent=37)

            db_path = root / 'nav.db'
            rows = (
                [(f'wf_{i}', 'wishfield', 'stardust') for i in range(50)]
                + [(f'st_{i}', 'stoneville', 'starlight_pursuit') for i in range(12)]
                + [(f'bm_{i}', 'breezy_meadow', 'stardust') for i in range(5)]
            )
            _seed_db(db_path, rows)

            # 请求 stardust 时优先命中带 stardust 节点的非占位区域 breezy_meadow，跳过占位 wishfield
            matched = preflight_live_collection(
                {'stardust': 2},
                db_path=db_path,
                learned_world_json=None,
                maps_root=maps_root,
            )
            self.assertTrue(matched.ok, matched.message)
            self.assertEqual(matched.region_id, 'breezy_meadow')
            self.assertEqual(matched.map_dir, maps_root / 'breezy_meadow')
            self.assertEqual(matched.matching_material_nodes, 5)
            self.assertEqual(matched.total_nodes, 67)

            # 请求库内无匹配材料时回退到节点最多的非占位区域 stoneville，并给出友好提示
            fallback = preflight_live_collection(
                {'blossoms': 2},
                db_path=db_path,
                learned_world_json=None,
                maps_root=maps_root,
            )
            self.assertTrue(fallback.ok, fallback.message)
            self.assertEqual(fallback.region_id, 'stoneville')
            self.assertEqual(fallback.region_nodes, 12)
            self.assertEqual(fallback.matching_material_nodes, 0)
            self.assertIn('stoneville', fallback.message)
            self.assertIn('blossoms', fallback.message)

    def test_preflight_rejects_when_only_placeholder_region_has_nodes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maps_root = root / 'maps'
            star_dir = _write_region_map(maps_root, 'star_sea', (20, 30, 180), accent=5)
            wish_dir = _write_region_map(maps_root, 'wishfield', (20, 30, 180), accent=5)
            (wish_dir / '_map-frame.png').write_bytes((star_dir / '_map-frame.png').read_bytes())

            db_path = root / 'nav.db'
            _seed_db(db_path, [('wf_1', 'wishfield', 'stardust')])

            res = preflight_live_collection(
                {'stardust': 2},
                db_path=db_path,
                learned_world_json=None,
                maps_root=maps_root,
            )
            self.assertFalse(res.ok)
            self.assertIn('wishfield', res.message)
            self.assertIn('非占位底图', res.message)

    def test_preflight_falls_back_to_learned_world_json_without_creating_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maps_root = root / 'maps'
            _write_region_map(maps_root, 'stoneville', (120, 90, 40), accent=23)
            missing_db = root / 'data' / 'nav.db'
            learned_json = root / 'data' / 'learned_world.json'
            learned_json.parent.mkdir(parents=True, exist_ok=True)
            learned_json.write_text(
                json.dumps(
                    {
                        'schema_version': 1,
                        'region_id': 'stoneville',
                        'resources': [
                            {'node_id': 'n1', 'region_id': 'stoneville', 'material_type': 'stardust', 'x': 1, 'y': 2},
                            {'node_id': 'n2', 'region_id': 'stoneville', 'material_type': 'stardust', 'x': 3, 'y': 4},
                        ],
                    }
                ),
                encoding='utf-8',
            )

            res = preflight_live_collection(
                {'stardust': 2},
                db_path=missing_db,
                learned_world_json=learned_json,
                maps_root=maps_root,
            )
            self.assertTrue(res.ok, res.message)
            self.assertEqual(res.source, 'learned_world_json')
            self.assertEqual(res.region_id, 'stoneville')
            self.assertEqual(res.region_nodes, 2)
            self.assertFalse(missing_db.exists(), '仅调用 preflight 时不应提前创建 nav.db')

    def test_run_session_live_passes_validated_non_placeholder_region_to_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maps_root = root / 'maps'
            star_dir = _write_region_map(maps_root, 'star_sea', (20, 30, 180), accent=5)
            wish_dir = _write_region_map(maps_root, 'wishfield', (20, 30, 180), accent=5)
            (wish_dir / '_map-frame.png').write_bytes((star_dir / '_map-frame.png').read_bytes())
            _write_region_map(maps_root, 'stoneville', (120, 90, 40), accent=23)

            db_path = root / 'nav.db'
            _seed_db(db_path, [('st_1', 'stoneville', 'stardust'), ('st_2', 'stoneville', 'stardust')])

            fake_app = MagicMock()
            fake_app.__enter__.return_value = fake_app
            fake_app.has_game_window.return_value = False

            messages: SimpleQueue = SimpleQueue()
            with patch.object(start_gui.sys, 'platform', 'win32'), patch.object(
                start_gui, 'AutonomousCollectorApp', return_value=fake_app
            ) as app_cls:
                run_session(
                    'stardust=2',
                    MODES[2],
                    False,
                    Event(),
                    messages,
                    db_path=db_path,
                    learned_world_json=None,
                    maps_root=maps_root,
                )

            app_cls.assert_called_once()
            cfg = app_cls.call_args.args[0]
            self.assertFalse(cfg.dry_run)
            self.assertEqual(cfg.region_id, 'stoneville')
            self.assertEqual(cfg.map_dir, maps_root / 'stoneville')
            self.assertFalse(cfg.auto_select_region)
            emitted = list(iter(messages.get_nowait, None))
            self.assertTrue(any('stoneville' in m for m in emitted))
            self.assertTrue(any('未找到游戏窗口' in m for m in emitted))

    def test_gui_launch_preflight_failure_shows_status_and_simulation_stays_intact(self) -> None:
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
            start_gui.main()

        tabs = root.winfo_children()[0]
        root.geometry('920x590')
        root.update()
        nav = tabs.nametowidget(tabs.select())
        nav.choose(2)
        root.update()

        friendly_err = '未检测到实机资源库（缺少 data/nav.db 与 data/learned_world.json）。'
        with patch.object(
            start_gui,
            'preflight_live_collection',
            return_value=LivePreflightResult(ok=False, message=friendly_err),
        ) as preflight_mock, patch.object(start_gui, 'Thread') as worker:
            nav.start.invoke()
            preflight_mock.assert_called_once()
            worker.assert_not_called()
            self.assertFalse(nav.running)
            self.assertEqual(nav.status.get(), friendly_err)

        # 离线模拟模式（设置 -> 开始模拟）不应被实机自检拦截
        with patch.object(start_gui, 'preflight_live_collection') as preflight_mock, patch.object(
            start_gui, 'Thread'
        ) as worker:
            nav.toggle_settings()
            root.update()
            nav.start.invoke()
            preflight_mock.assert_not_called()
            worker.assert_called_once()
            self.assertEqual(worker.call_args.kwargs['args'][1], DEMO)
            stop, messages = worker.call_args.kwargs['args'][-2:]
            stop.set()
            messages.put(None)
            root.after(200, root.quit)
            root.mainloop()
            self.assertFalse(nav.running)

    def test_local_synced_repo_assets_pass_live_preflight(self) -> None:
        db_path = REPO_ROOT / 'data' / 'nav.db'
        learned_json = REPO_ROOT / 'data' / 'learned_world.json'
        maps_root = REPO_ROOT / 'maps'
        if not db_path.is_file() or not (maps_root / 'stoneville' / '_map-frame.png').is_file():
            self.skipTest('local runtime data/nav.db or synced 6-region maps not present')

        res = preflight_live_collection(
            {'stardust': 2},
            db_path=db_path,
            learned_world_json=learned_json,
            maps_root=maps_root,
        )
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.source, 'db')
        self.assertEqual(res.region_id, 'stoneville')
        self.assertNotEqual(res.region_id, 'wishfield')
        self.assertEqual(res.total_nodes, 226)
        self.assertEqual(res.region_nodes, 107)


if __name__ == '__main__':
    unittest.main()
