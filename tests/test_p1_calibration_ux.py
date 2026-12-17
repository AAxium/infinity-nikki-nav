"""Batch 3 P1-10 regression tests for Calibration Center & mark_flow UX fixes.

Covers:
  1. AST purity guard: zero forbidden imports (`ok`, `pynput`, `PySide6`, `shiboken6`).
  2. Cross-drive Windows save handling (`CrossDrivePathError`, `copy_screenshot_alongside`,
     `save_marks(..., copy_cross_drive=True)`, and `Calibration.save()` cross-drive prompt).
  3. Cached 1080p canvas redraws (0 extra `LANCZOS` resizes on listbox click / drag finish at
     constant size) and debounced `<Configure>` resize (`_schedule_draw`).
  4. `inspect_marks()` distinction between dangerous false-positive match (`误匹配高危冲突`)
     and safe rejection (`未匹配(数值冲突)`), preserving `"冲突"` substring; `"daily": null`
     resilience; missing `'markers'` friendly error; and multi-slash numeric names.
  5. Drag-box UX: live drag dimension readout, `< 8px` tiny-drag rejection notice, marker
     overwrite (`overwrite=True`), and marker deletion (`delete_mark` / `delete_selected`).
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from console.calibration import Calibration, inspect_marks  # noqa: E402
from console.visual import theme  # noqa: E402
from core.reference_frame import load_source  # noqa: E402
from examples.build_calibration import make  # noqa: E402
from tasks.visual_flow import load_profile  # noqa: E402
from tools.mark_flow import (  # noqa: E402
    CrossDrivePathError,
    copy_screenshot_alongside,
    delete_mark,
    save_marks,
)

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class TestP1CalibrationAstPurity(unittest.TestCase):
    """AST zero forbidden imports check for P1-10 files."""

    def test_zero_forbidden_imports(self) -> None:
        targets = [
            REPO_ROOT / 'console' / 'calibration.py',
            REPO_ROOT / 'tools' / 'mark_flow.py',
            Path(__file__).resolve(),
        ]
        violations = []
        for path in targets:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in FORBIDDEN_ROOTS:
                            violations.append((str(path.relative_to(REPO_ROOT)), node.lineno, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in FORBIDDEN_ROOTS:
                        violations.append((str(path.relative_to(REPO_ROOT)), node.lineno, node.module))
        self.assertEqual([], violations, f'Forbidden imports found: {violations}')


class TestMarkFlowCrossDriveAndDelete(unittest.TestCase):
    """Unit tests for tools/mark_flow.py cross-drive handling, overwrite, and delete_mark."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'cal'
        make(self.folder)

    def test_cross_drive_raises_friendly_error_and_copy_alongside_succeeds(self) -> None:
        shot = self.folder / 'changed.png'
        out_dir = self.root / 'other_drive_profile'
        profile = out_dir / 'markers.json'
        boxes = {'count/9': [375, 310, 140, 100]}

        real_relpath = os.path.relpath

        def _fake_relpath(p, start):
            if Path(p).resolve() == shot.resolve():
                raise ValueError("path is on mount 'D:', start on mount 'C:'")
            return real_relpath(p, start)

        with patch('tools.mark_flow.os.path.relpath', side_effect=_fake_relpath):
            with self.assertRaises(CrossDrivePathError) as ctx:
                save_marks(profile, shot, boxes, copy_cross_drive=False)
            self.assertIn('不同磁盘驱动器', str(ctx.exception))
            self.assertFalse(profile.exists())

            save_marks(profile, shot, boxes, copy_cross_drive=True)

        self.assertTrue(profile.is_file())
        self.assertTrue((out_dir / 'changed.png').is_file())
        cfg, markers = load_profile(profile)
        self.assertEqual(cfg['markers']['count/9'][0], 'changed.png')
        self.assertTrue(markers.matches(load_source(shot), 'count/9', numeric=True))

        # Copying a different file with the same name must not clobber existing changed.png
        other_src_dir = self.root / 'src2'
        other_src_dir.mkdir()
        alt = other_src_dir / 'changed.png'
        alt.write_bytes((self.folder / 'reference.png').read_bytes())
        copied = copy_screenshot_alongside(profile, alt)
        self.assertEqual(copied.name, 'changed_1.png')
        # Re-copying identical bytes reuses existing file without creating _2
        reused = copy_screenshot_alongside(profile, shot)
        self.assertEqual(reused.name, 'changed.png')

    def test_overwrite_and_delete_mark(self) -> None:
        shot = self.folder / 'changed.png'
        profile = self.folder / 'editable.json'
        save_marks(profile, shot, {'count/9': [375, 310, 140, 100]})

        # Duplicate rejected by default
        with self.assertRaises(ValueError):
            save_marks(profile, shot, {'count/9': [376, 310, 138, 100]})

        # Overwrite succeeds when overwrite=True
        save_marks(profile, shot, {'count/9': [376, 310, 138, 100]}, overwrite=True)
        cfg = json.loads(profile.read_text(encoding='utf-8'))
        self.assertEqual(cfg['markers']['count/9'][1:], [376, 310, 138, 100])

        # Delete removes marker and cleans daily references if present
        cfg['daily'] = {'score': {'count/9': 9}, 'energy': {}, 'rows': [{'count/9': {'kind': 'done'}}]}
        profile.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
        self.assertTrue(delete_mark(profile, 'count/9'))
        self.assertFalse(delete_mark(profile, 'count/9'))
        after = json.loads(profile.read_text(encoding='utf-8'))
        self.assertNotIn('count/9', after['markers'])
        self.assertNotIn('count/9', after['daily']['score'])
        self.assertNotIn('count/9', after['daily']['rows'][0])


class TestInspectMarksCollisionsAndResilience(unittest.TestCase):
    """Unit tests for inspect_marks() collision distinction and malformed JSON resilience."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / 'cal'
        make(self.folder)

    def test_distinguishes_high_risk_false_positive_from_safe_rejection(self) -> None:
        frame = load_source(self.folder / 'changed.png')
        cfg, markers = load_profile(self.folder / 'markers.json')

        # 1. Safe template rejection (matches=False, digits=9 != expected=4)
        real_results = list(inspect_marks(cfg, markers, frame))
        name, _rect, status_rej, ok_rej = real_results[1]
        self.assertEqual(name, 'count/4')
        self.assertFalse(ok_rej)
        self.assertIn('冲突', status_rej)
        self.assertIn('未匹配', status_rej)
        self.assertNotIn('高危', status_rej)
        self.assertIn('读到 9', status_rej)

        # 2. Dangerous false-positive match (matches=True despite digits=9 != expected=4)
        fake_markers = SimpleNamespace(matches=lambda *_a, **_kw: True)
        fp_results = list(inspect_marks(cfg, fake_markers, frame))
        _, _, status_fp, ok_fp = fp_results[1]
        self.assertFalse(ok_fp)
        self.assertIn('高危', status_fp)
        self.assertIn('冲突', status_fp)
        self.assertIn('读到 9', status_fp)

    def test_daily_null_and_multislash_numeric_names_and_missing_markers(self) -> None:
        frame = load_source(self.folder / 'changed.png')
        cfg, markers = load_profile(self.folder / 'markers.json')

        # "daily": null must not throw AttributeError
        cfg_null_daily = dict(cfg, daily=None)
        results = list(inspect_marks(cfg_null_daily, markers, frame))
        self.assertEqual(len(results), len(cfg['markers']))

        # Multi-slash numeric marker name (e.g., count/4/alt) must still parse expected=4
        rect = cfg['markers']['count/4']
        cfg_ms = {'markers': {'count/4/alt': rect}, 'daily': None}
        fake_markers = SimpleNamespace(matches=lambda *_a, **_kw: False)
        ms_res = list(inspect_marks(cfg_ms, fake_markers, frame))
        self.assertIn('读到 9', ms_res[0][2])
        self.assertIn('冲突', ms_res[0][2])

        # Missing markers raises clear ValueError
        with self.assertRaisesRegex(ValueError, 'markers'):
            list(inspect_marks({'score': 100}, fake_markers, frame))


class TestCalibrationCenterUiUx(unittest.TestCase):
    """GUI tests for Calibration redraw cache, resize debounce, malformed JSON, drag/overwrite/delete UX."""

    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.root = tk.Tk()
        except tk.TclError as err:
            raise unittest.SkipTest(str(err))
        cls.root.withdraw()
        theme(cls.root)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.root.destroy()
        except tk.TclError:
            pass

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root_dir = Path(tmp.name)
        self.folder = self.root_dir / '样例'
        make(self.folder)
        self.view = Calibration(self.root)
        self.addCleanup(self._close_view)
        self.view.geometry('840x480')
        self.root.update()

    def _close_view(self) -> None:
        try:
            if self.view.winfo_exists():
                self.view.destroy()
        except tk.TclError:
            pass

    def test_1080p_redraw_cache_hit_and_configure_debounce(self) -> None:
        # Build a 1920x1080 screenshot so we exercise 1080p LANCZOS caching
        hd_src = cv2.resize(load_source(self.folder / 'changed.png'), (1920, 1080), interpolation=cv2.INTER_NEAREST)
        hd_path = self.folder / 'hd_1080p.png'
        ok, enc = cv2.imencode('.png', hd_src)
        self.assertTrue(ok)
        enc.tofile(str(hd_path))

        self.view.open(hd_path, self.folder / 'markers.json')
        self.assertIsNotNone(self.view._photo_cache_key)

        # Clicking listbox items & finishing a drag at the same canvas size must hit cache (0 LANCZOS resizes)
        with patch.object(self.view._source_rgb, 'resize', wraps=self.view._source_rgb.resize) as spy_resize:
            self.view.items.selection_set(0)
            self.view.select(None)
            self.view.items.selection_clear(0, 'end')
            self.view.items.selection_set(1)
            self.view.select(None)
            self.view.show((375, 310, 140, 100), True)
            self.assertEqual(spy_resize.call_count, 0, 'Expected cached PhotoImage with 0 extra resizes')

        # Rapid <Configure> bursts must be debounced into a single pending after job
        with patch.object(self.view, 'draw') as spy_draw:
            for _ in range(5):
                self.view._schedule_draw()
            self.assertEqual(spy_draw.call_count, 0, 'Configure must debounce instead of synchronous draw')
            self.assertIsNotNone(self.view._resize_job)

    def test_missing_markers_json_shows_friendly_error_not_raw_keyerror(self) -> None:
        bad_json = self.folder / 'daily_only.json'
        bad_json.write_text(json.dumps({'score': 100, 'energy': 80}), encoding='utf-8')
        self.view.open(self.folder / 'changed.png')
        with patch('console.calibration.messagebox.showerror') as mock_err:
            self.view.open(self.folder / 'changed.png', bad_json)
        mock_err.assert_called_once()
        msg = mock_err.call_args[0][1]
        self.assertIn('markers', msg)
        self.assertNotEqual(msg, "'markers'")
        self.assertIn('markers', self.view.note.cget('text'))

    def test_drag_live_readout_tiny_box_rejection_overwrite_and_delete(self) -> None:
        self.view.open(self.folder / 'changed.png', self.folder / 'markers.json')
        orig_count = len(self.view.results)
        self.assertGreaterEqual(orig_count, 2)

        # 1. Live drag readout during B1-Motion
        x0, y0, x1, y1 = map(round, self.view.bounds((375, 310, 140, 100)))
        self.view.press(SimpleNamespace(x=x0, y=y0))
        self.view.drag(SimpleNamespace(x=x1, y=y1))
        self.assertIn('拖框中', self.view.coords.cget('text'))
        self.assertIn('×', self.view.coords.cget('text'))

        # 2. Tiny (< 8px) drag rejected with explicit note feedback
        self.view.press(SimpleNamespace(x=x0, y=y0))
        self.view.finish(SimpleNamespace(x=x0 + 2, y=y0 + 2))
        self.assertIn('过小', self.view.note.cget('text'))
        self.assertIn('8 px', self.view.note.cget('text'))
        self.assertIsNone(self.view.selection)

        # 3. Overwrite existing marker via Calibration.save()
        self.view.show((375, 310, 140, 100), True)
        self.view.name.insert(0, 'count/4')
        with patch('console.calibration.messagebox.askyesno', return_value=True) as mock_ask:
            self.view.save()
        self.assertEqual(mock_ask.call_args[0][0], '覆盖标记')
        self.assertEqual(len(self.view.results), orig_count)

        # 4. Select existing marker and delete via delete_selected()
        self.view.items.selection_set(0)
        self.view.select(None)
        self.assertEqual(str(self.view.delete_button.cget('state')), 'normal')
        removed_name = self.view.results[0][0]
        with patch('console.calibration.messagebox.askyesno', return_value=True):
            self.view.delete_selected()
        self.assertEqual(len(self.view.results), orig_count - 1)
        self.assertNotIn(removed_name, [r[0] for r in self.view.results])
        self.assertIn('已删除', self.view.note.cget('text'))

    def test_calibration_save_cross_drive_prompt_copies_and_succeeds(self) -> None:
        self.view.open(self.folder / 'changed.png')
        self.view.show((375, 310, 140, 100), True)
        self.view.name.insert(0, 'count/9')
        dest_profile = self.root_dir / 'cross_drive_out' / 'new.json'
        real_relpath = os.path.relpath

        def _fake_relpath(p, start):
            if Path(p).resolve() == (self.folder / 'changed.png').resolve():
                raise ValueError("path is on mount 'D:', start on mount 'C:'")
            return real_relpath(p, start)

        with (
            patch('console.calibration.filedialog.asksaveasfilename', return_value=str(dest_profile)),
            patch('tools.mark_flow.os.path.relpath', side_effect=_fake_relpath),
            patch('console.calibration.messagebox.askyesno', return_value=True) as mock_ask,
        ):
            self.view.save()

        self.assertEqual(mock_ask.call_args[0][0], '跨盘保存')
        self.assertTrue(dest_profile.is_file())
        self.assertTrue((dest_profile.parent / 'changed.png').is_file())
        self.assertEqual(len(self.view.results), 1)
        self.assertTrue(self.view.results[0][3])


if __name__ == '__main__':
    unittest.main(verbosity=2)
