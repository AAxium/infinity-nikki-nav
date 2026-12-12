"""实机前台等待、区域选择与 HUD 消失回归，无需游戏窗口。"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import numpy as np

import launcher
import start_nav
from core.vision.minimap_preprocess import MinimapConfig, MinimapPreprocessor


class LiveGuardTests(unittest.TestCase):
    def test_already_focused(self):
        window = Mock()
        window.is_foreground.return_value = True
        launcher.wait_for_foreground(window)
        window.bring_to_front.assert_not_called()

    def test_delayed_manual_focus(self):
        window = Mock()
        window.is_foreground.side_effect = [False, False, False, True]
        window.bring_to_front.return_value = False
        with patch('launcher.time.sleep') as sleep, redirect_stdout(StringIO()):
            launcher.wait_for_foreground(window)
        sleep.assert_called_once()
        window.bring_to_front.assert_called_once()

    def test_timeout_does_not_keep_stealing_focus(self):
        window = Mock()
        window.is_foreground.return_value = False
        with redirect_stdout(StringIO()), self.assertRaises(RuntimeError):
            launcher.wait_for_foreground(window, timeout=0)
        window.bring_to_front.assert_called_once()

    def test_cached_circle_cannot_validate_menu(self):
        frame = np.random.default_rng(7).integers(40, 210, (540, 960, 3), dtype=np.uint8)
        pre = MinimapPreprocessor(MinimapConfig(auto_detect_circle=True, require_current_circle=True))
        ring = np.float32([[[90, 60, 52]]])
        other = np.float32([[[160, 110, 45]]])
        with patch('cv2.HoughCircles', side_effect=[ring, None, other, ring]):
            self.assertFalse(pre.preprocess(frame).is_occluded)
            for _ in range(2):
                invalid = pre.preprocess(frame)
                self.assertTrue(invalid.is_occluded)
                self.assertFalse(invalid.terrain_mask.any())
            self.assertFalse(pre.preprocess(frame).is_occluded)

    def test_live_collection_does_not_guess_region(self):
        for args in ([], ['--region', 'auto'], ['--region', 'missing_map']):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                start_nav.main(args)
            self.assertEqual(caught.exception.code, 2)

    def test_region_resolves_own_map(self):
        with patch('start_nav.AutonomousCollectorApp') as app, redirect_stdout(StringIO()):
            app.return_value.__enter__.return_value.probe_live_localization.return_value = {}
            start_nav.main(['--dry-run', '--probe-live', '--region', 'star_sea'])
            self.assertEqual(app.call_args.args[0].map_dir, Path('maps/star_sea'))
