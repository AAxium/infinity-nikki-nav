"""用合成地形、小地图及计数复核洞窟只读跟跑，不需要本机视频。"""
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from tasks.pursuit_cave import COUNTS, REPLAY, CaveGuide, CaveProgress, anchors
from tasks.pursuit_cave_landmarks import (
    LANDMARKS, OFFSETS, CaveLandmarks, LandmarkTracker, Match, reference_frames,
)
from tools.cave_landmarks import check_pairs, check_stream, run


class LandmarkTest(TestCase):
    def test_templates_separate_from_counts_and_do_not_cross_gaps(self):
        refs = reference_frames()
        self.assertEqual(len(LANDMARKS), 30)
        self.assertEqual(sorted(set(m.count for m in LANDMARKS)), list(COUNTS[:-1]))
        self.assertEqual(len(set(refs.flat)), refs.size)
        self.assertFalse(set(refs.flat).intersection(anchors()))
        self.assertTrue((refs % 3 == 0).all())
        self.assertTrue((np.diff(refs.ravel()) > 0).all())
        self.assertEqual(len(set(m.name for m in LANDMARKS)), len(LANDMARKS))
        for row, mark in zip(refs, LANDMARKS):
            frames = REPLAY['confirmed_frames']
            n = COUNTS.index(mark.count)
            self.assertGreater(row[0], frames[str(mark.count)])
            self.assertLess(row[-1], frames[str(COUNTS[n+1])])
            self.assertTrue(any(t[0]*6 <= row[0] and row[-1] <= (t[0]+len(t)//2-1)*6
                                for t in REPLAY['tracks']))

    def test_tracker_checks_direction_temporal_gap_counts_and_suppresses_repeats(self):
        a, b = Match(0, 1), Match(0, 2)
        for bad in (None, Match(0, 1), Match(0, 0), Match(0, 4), Match(1, 2)):
            t = LandmarkTracker()
            self.assertIsNone(t.observe(a, 0, 20.))
            self.assertIsNone(t.observe(bad, 0, 20.1))
        for stamp in (20., 19., 20.251, math.inf, math.nan):
            t = LandmarkTracker()
            self.assertIsNone(t.observe(a, 0, 20.))
            self.assertIsNone(t.observe(b, 0, stamp))
        for count in (None, 3, 40):
            t = LandmarkTracker()
            t.observe(a, 0, 0.)
            self.assertIsNone(t.observe(b, count, .1))
            self.assertIsNone(t.observe(b, 0, .2))
        t = LandmarkTracker()
        t.observe(a, 0, 5000.)
        self.assertEqual(t.observe(b, 0, 5000.25), LANDMARKS[0])
        self.assertIsNone(t.observe(a, 0, 5000.35))
        self.assertIsNone(t.observe(b, 0, 5000.45))
        t.observe(Match(2, 2), 3, 5000.55)
        self.assertEqual(t.observe(Match(2, 3), 3, 5000.65), LANDMARKS[2])
        t.observe(Match(1, 2), 3, 5000.75)
        self.assertIsNone(t.observe(Match(1, 3), 3, 5000.85))

    def test_scene_map_identity_and_ambiguity(self):
        rng = np.random.default_rng(509)
        n = reference_frames().size
        scenes = rng.integers(0, 255, (n, 60, 120), np.uint8)
        maps = rng.normal(size=(n, 1212)).astype(np.float32)
        maps /= np.linalg.norm(maps, axis=1, keepdims=True)
        finder = CaveLandmarks(scenes, maps)
        self.assertEqual(finder.match(scenes[0], maps[0]), Match(0, 0))
        self.assertIsNone(finder.match(scenes[1], maps[0]))
        self.assertIsNone(finder.match(scenes[0], np.zeros_like(maps[0])))
        changed = scenes[0].copy()
        changed[:, 48:72] = 0
        self.assertEqual(finder.match(changed, maps[0]), Match(0, 0))
        for j in (2, len(OFFSETS)):
            a, b = scenes.copy(), maps.copy()
            a[j], b[j] = scenes[0], maps[0]
            self.assertIsNone(CaveLandmarks(a, b).match(scenes[0], maps[0]))
        with self.assertRaises(ValueError):
            CaveLandmarks(scenes[:3], maps)
        with self.assertRaises(ValueError):
            CaveLandmarks(np.zeros_like(scenes), maps)
        maps[2, 3] = np.nan
        with self.assertRaises(ValueError):
            CaveLandmarks(scenes, maps)

    def test_wrong_source_or_stale_data_cannot_export_a_locator(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / 'landmarks.npz'
            with patch('tools.cave_landmarks.cv2.VideoCapture') as cap:
                cap.return_value.isOpened.return_value = False
                with self.assertRaisesRegex(ValueError, 'P3'):
                    run(Path('unexpected.mp4'), path)
                cap.return_value.release.assert_called_once()
            self.assertFalse(path.exists())
            path.write_bytes(b'')
            with self.assertRaises(ValueError):
                CaveLandmarks.load(path)
            np.savez(path, frames=reference_frames(), counts=[0] * len(LANDMARKS))
            with self.assertRaisesRegex(ValueError, '更新'):
                CaveLandmarks.load(path)

    def test_wrong_panel_and_missing_group_cancel_a_landmark_without_changing_progress(self):
        rng = np.random.default_rng(333)
        counters = rng.integers(0, 255, (len(COUNTS), 45, 80, 3), np.uint8)
        panels = rng.integers(0, 255, (len(COUNTS), 73, 86, 3), np.uint8)
        progress = CaveProgress(counters, panels)
        locator = Mock()
        guide = CaveGuide(progress, locator)

        def read(timestamp, c=0, p=0, phase=1):
            frame = np.zeros((480, 852, 3), np.uint8)
            frame[75:120, 390:470] = counters[c]
            frame[145:218, 78:164] = panels[p]
            locator.locate.return_value = Match(0, phase)
            return guide.read(frame, timestamp)

        self.assertEqual(read(1), (None, None))
        self.assertIsNone(guide.tracker.pending)
        self.assertIn('0/40', read(1.1)[0])
        self.assertEqual(read(1.2, p=1, phase=2), (None, None))
        self.assertEqual(read(1.3, phase=2), (None, None))
        self.assertEqual(read(1.4), (None, None))
        self.assertEqual(read(1.5, c=2, p=2, phase=2), (None, None))
        self.assertEqual(read(1.6, phase=2), (None, None))
        self.assertEqual(read(1.7), (None, None))
        self.assertEqual(read(1.8, phase=2), (None, LANDMARKS[0]))
        self.assertEqual(progress.milestones.confirmed, 0)
        self.assertEqual(progress.milestones.expected, 3)
        self.assertEqual(read(math.nan, 1, 1), (None, None))
        self.assertEqual(read(1.9, 1, 1), (None, None))
        self.assertIn('3/40', read(2., 1, 1)[0])

    def test_reject_reverse_or_remote_matches_even_when_first_hint_was_valid(self):
        i = LANDMARKS[0].frame
        a, b = Match(0, 1), Match(0, 2)
        hits = {i-2: a, i+1: b}
        self.assertEqual(check_pairs(hits)['forward_pairs'], 1)
        with self.assertRaisesRegex(ValueError, '倒序'):
            check_pairs({i-2: b, i+1: a})
        with self.assertRaisesRegex(ValueError, '窗外'):
            check_pairs({**hits, i+30: a, i+33: b})

    def test_report_requires_all_visual_and_counter_receipts(self):
        counts = [[n, REPLAY['confirmed_frames'][str(n)]] for n in COUNTS]
        landmarks = [[j, m.frame+1] for j, m in enumerate(LANDMARKS)]
        row = dict(phase=1, size='original', counts=counts, landmarks=landmarks)
        check_stream(row)
        for bad in (dict(counts=counts[1:]), dict(landmarks=landmarks[:-1]), dict(phase=2)):
            with self.assertRaises(ValueError):
                check_stream({**row, **bad})
