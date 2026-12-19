import unittest

import numpy as np

from tools.audit_pursuit_maps import select_area
from tools.locate_pursuit import describe_match

from tasks.pursuit_replay import (MAP_LAYOUTS, Match, RouteMotion, CounterReader, Milestones, ReplayLocator,
                                  consistent_progress, map_signature, signature)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(19)
        self.frames = rng.integers(0, 256, (6, 240, 426, 3), dtype=np.uint8)
        replay = dict(hz=5, tracks=[[0, 0, 0, 1, 1], [20, 0, 0, 1, 1]],
                      groups=[dict(observed=1, scene='桥', last=4),
                              dict(observed=5, scene='池', last=8)])
        self.refs = [(t, signature(f)) for t, f in zip([0, .2, .4, 4, 4.2], self.frames)]
        self.locator = ReplayLocator(replay, self.refs)

    def test_loss_cut_and_recovery(self):
        locate = self.locator.locate
        self.assertIsNone(locate(self.frames[0]))
        self.assertEqual(locate(self.frames[1]).target, 4)
        self.assertIsNone(locate(self.frames[5]))
        self.assertIsNone(locate(self.frames[0]))
        self.assertIsNone(locate(self.frames[3]))
        recovered = locate(self.frames[4])
        self.assertEqual((recovered.segment, recovered.scene, recovered.target), (2, '池', 8))
        self.assertEqual(locate(self.frames[4]).target, 8)
        self.assertIsNone(locate(np.zeros_like(self.frames[0])))

    def test_gap_has_no_guidance(self):
        self.locator.locate(self.frames[1])
        match = self.locator.locate(self.frames[2])
        self.assertIsNone(match.segment)
        self.assertIsNone(match.target)

    def test_repeated_landmark_is_ambiguous(self):
        locator = ReplayLocator(self.locator.replay, self.refs + [(8, self.refs[0][1])])
        for _ in range(3):
            self.assertIsNone(locator.locate(self.frames[0]))

    def test_duplicate_and_missing_counts_do_not_advance(self):
        progress = Milestones([{'last': 4}, {'last': 8}])
        for reading in [4, 8, None]:
            self.assertFalse(progress.update(reading))
        self.assertTrue(progress.update(0))
        for reading in [0, 6, 8, 40]:
            self.assertFalse(progress.update(reading))
        self.assertEqual(progress.confirmed, 0)
        self.assertTrue(progress.update(4))
        self.assertTrue(progress.update(8))
        self.assertFalse(progress.update(None))
        self.assertIsNone(progress.expected)

    def test_ambiguous_and_interrupted_counter(self):
        a, b = self.frames[:2, :45, :80]
        reader = CounterReader({0: a, 4: b})
        for frame in (a, b, np.zeros_like(a), b):
            self.assertIsNone(reader.read(frame))
        self.assertEqual(reader.read(b), 4)
        ambiguous = CounterReader({0: a, 4: a})
        for _ in range(3):
            self.assertIsNone(ambiguous.read(a))

    def test_counter_conflict(self):
        route = dict(start=12, groups=[dict(last=4, near=20, observed=22),
                                      dict(last=8, near=34, observed=37)])
        self.assertFalse(consistent_progress(route, 8, 25))
        self.assertTrue(consistent_progress(route, 4, 33))
        self.assertFalse(consistent_progress(route, 0, 35))

    def test_enlarged_map_with_caption(self):
        import cv2
        base = np.zeros((480, 852, 3), np.uint8)
        enlarged = base.copy()
        tile = cv2.resize(self.frames[0][:12, :12], (96, 96))
        base[16:112, 25:121] = tile
        enlarged[17:237, :220] = cv2.resize(tile, (220, 220))
        enlarged[18:46, :220] = 255
        refs = [(0, map_signature(base, MAP_LAYOUTS[0]))]
        locator = ReplayLocator(self.locator.replay, refs, minimap=True)
        self.assertIsNone(locator.locate(enlarged))
        self.assertIsNone(locator.locate(enlarged))
        self.assertEqual(locator.candidates, 1)
        for _ in range(6):
            self.assertIsNone(locator.locate(enlarged))
        self.assertIsNone(locator.locate(np.zeros_like(base)))

    def test_motion_resets_at_gap_and_turnaround(self):
        motion = RouteMotion()
        def observe(t, segment=1):
            return motion.observe(Match(t, .95, segment, '桥', 4))
        self.assertEqual([observe(t) for t in [1, 1.5, 2]][-1], 'forward')
        observe(1.5)
        self.assertEqual(observe(1), 'backtracking')
        self.assertEqual(observe(1, 2), 'acquiring')
        self.assertEqual(motion.observe(None), 'unknown')
        self.assertEqual([observe(1) for _ in range(3)][-1], 'stationary')

    def test_map_requires_spatial_support_after_loss(self):
        replay = dict(hz=5, tracks=[[0] + [0, 0] * 51],
                      groups=[dict(observed=10, scene='桥', last=4)])
        locator = ReplayLocator(replay, zip(np.arange(10) / 2, np.eye(10)), minimap=True)
        scores = np.eye(10)
        for i in range(4):
            self.assertIsNone(locator.match_scores(scores[i]))
        self.assertEqual(locator.match_scores(scores[4]).target, 4)
        for _ in range(22):
            self.assertIsNone(locator.match_scores(np.zeros(10)))
        for i in (4, 5, 6):
            self.assertIsNone(locator.match_scores(scores[i]))

    def test_abstain_on_short_or_ambiguous_clip(self):
        self.assertIsNone(select_area({'A': 9, 'B': 0}))
        self.assertIsNone(select_area({'A': 42, 'B': 35}))
        self.assertEqual(select_area({'A': 42, 'B': 2}), 'A')

    def test_conflict_hides_position_and_resets_motion(self):
        motion = RouteMotion()
        route = dict(start=12, groups=[dict(last=4, near=20, observed=22),
                                      dict(last=8, near=34, observed=37)])
        match = Match(34, .94, 1, '池', 8)
        row = describe_match(40, match, motion, (route, 0))
        self.assertEqual(row['state'], 'conflict')
        self.assertNotIn('reference_s', row)
        self.assertNotIn('expected', row)
        self.assertEqual(describe_match(41, match, motion, (route, 4))['motion'], 'acquiring')
