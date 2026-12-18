import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from core.input_ctrl import Win32MouseDriver
from core.vision.collectible_detector import PickupReceipt
from examples.build_flows import make
from start_flow import Replay, run, save_capture
from tasks.visual_flow import image, load_profile
from tools.mark_flow import save_marks


class FullHDTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        real_imencode = cv2.imencode
        fast_params = [cv2.IMWRITE_PNG_COMPRESSION, 1]
        if hasattr(cv2, 'IMWRITE_PNG_FILTER') and hasattr(cv2, 'IMWRITE_PNG_FILTER_NONE'):
            fast_params.extend([cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_NONE])
        self._fast_png_params = fast_params

        def fast_png_imencode(ext, img, params=None):
            if params is None and ext.lower() == '.png':
                return real_imencode(ext, img, fast_params)
            return real_imencode(ext, img, params) if params is not None else real_imencode(ext, img)

        patcher = patch.object(cv2, 'imencode', side_effect=fast_png_imencode)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_original_marker_receipt_and_offset_client(self):
        raw = np.full((1080, 1920, 3), 30, np.uint8)
        raw[980:1060, 1800:1912] = np.random.default_rng(42).integers(
            0, 256, (80, 112, 3), dtype=np.uint8
        )
        live = cv2.resize(raw, (960, 540), interpolation=cv2.INTER_AREA)
        path = self.root / '原图.png'
        save_capture(path, Mock(raw_bgr=raw, norm_bgr=live), full_hd=True)
        np.testing.assert_array_equal(cv2.imdecode(np.fromfile(path, np.uint8), 1), raw)
        np.testing.assert_array_equal(image(path), live)
        rect = [900, 490, 56, 40]
        profile = self.root / 'profile.json'
        save_marks(profile, path, {'图标': rect})
        _, markers = load_profile(profile)
        self.assertTrue(markers.matches(live, '图标'))
        point = markers.regions['图标'][2]
        screen = Win32MouseDriver.norm_to_screen(*point, (61, 33, 1981, 1113))
        self.assertEqual(screen, (1917, 1053))
        receipt = PickupReceipt.load(self.root, dict(file=path.name, rect=rect, quantity=2))
        self.assertTrue(receipt.matches(live))
        self.assertFalse(receipt.matches(np.zeros_like(live)))

    def test_daily_and_four_wheels_same_actions(self):
        for name in ('daily', 'pursuit'):
            with self.subTest(name=name):
                folder = self.root / name
                make(folder, **{name: True})
                config, markers = load_profile(folder / 'profile.json')
                baseline = Replay(folder / 'frames')
                run(config, markers, baseline, Mock())
                self.assertTrue(baseline.sent)
                hd = folder / 'full_hd'
                hd.mkdir()
                encoded_cache = {}
                for frame in (folder / 'frames').glob('*.png'):
                    sig = frame.read_bytes()
                    dst = hd / frame.name
                    cached = encoded_cache.get(sig)
                    if cached is not None:
                        dst.write_bytes(cached)
                    else:
                        raw = cv2.resize(image(frame), (1920, 1080), interpolation=cv2.INTER_NEAREST)
                        save_capture(dst, Mock(raw_bgr=raw), full_hd=True)
                        encoded_cache[sig] = dst.read_bytes()
                device = Replay(hd)
                self.assertEqual(run(config, markers, device, Mock()), 'completed')
                self.assertEqual(device.sent, baseline.sent)

    def test_wrong_size_refused_before_writing_or_matching(self):
        path = self.root / 'wrong.png'
        frame = np.zeros((1080, 1918, 3), np.uint8)
        with self.assertRaisesRegex(ValueError, '1918×1080'):
            save_capture(path, Mock(raw_bgr=frame), full_hd=True)
        self.assertFalse(path.exists())
        cv2.imencode('.png', frame, self._fast_png_params)[1].tofile(path)
        with self.assertRaisesRegex(ValueError, '1918×1080'):
            image(path)
