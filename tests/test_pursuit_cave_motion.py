"""只使用合成小地图与画面向量，不依赖本地视频或实机设备。"""
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from tasks.pursuit_cave import COUNTS, REPLAY
from tasks.pursuit_cave_hud import FIRST
from tasks.pursuit_cave_motion import CaveMotion, SPECIAL, continuous, direction, flow, match_scene, turn, yaw
from tools.cave_actions import action_report, simulate, verify_clips


class MotionTests(TestCase):
    def test_camera_sector_wins_over_center_arrow(self):
        y, x = np.mgrid[-55:55, -55:55]
        image = np.full((110, 110, 3), 65, np.uint8)
        self.assertIsNone(yaw(image))
        for heading in (-165, -85, 0, 92, 159):
            tile = image.copy()
            tile[np.abs((np.degrees(np.arctan2(y, x)) - heading + 180) % 360 - 180) < 45] = 114
            tile[50:59, 52:64] = 255
            self.assertAlmostEqual(yaw(tile), heading, delta=2)

    def test_relative_motion_and_refusal_of_ambiguous_bearings(self):
        rng = np.random.default_rng(21)
        image = cv2.GaussianBlur(rng.integers(0, 255, (110, 110, 3), np.uint8), (5, 5), 1)
        vector = flow(image, np.roll(image, 4, axis=0))
        self.assertAlmostEqual(vector[0], 4, delta=.2)
        self.assertAlmostEqual(vector[1], -90, delta=2)
        for heading, key in ((-90, 'W'), (0, 'A'), (90, 'S'), (179, 'D')):
            self.assertEqual(direction([heading] * 7, [vector, vector]), key)
        self.assertIsNone(direction([None]*7, [vector, vector]))
        self.assertIsNone(direction([-45]*7, [vector, vector]))
        self.assertIsNone(direction([-90]*7, [vector, (4, 0)]))
        self.assertIsNone(direction([-90]*7, [vector, (.2, -90)]))
        self.assertIsNone(direction([-90]*7, [vector, None]))
        self.assertIsNone(flow(np.zeros_like(image), image))

    def test_turn_wrap_and_missing_or_erratic_measurements(self):
        self.assertEqual(turn([-166, -171, -178, 175, 170, 166, 160]), -34)
        self.assertEqual(turn([10, 11, None, 27, 33, 38, 45]), 35)
        self.assertIsNone(turn([0, 0, None, None, None, 41, 42]))
        self.assertIsNone(turn([0, 20, 0, 18, 19, 27, 33]))
        self.assertIsNone(turn([0, 0, 0, 100, 100, 100, 100]))

    def test_gaps_and_special_windows_never_generate_walk_or_extra_jump(self):
        self.assertTrue(continuous(120, 126))
        self.assertFalse(continuous(470, 485))
        self.assertFalse(continuous(2311, 2365))
        motion = CaveMotion()
        motion.maps = dict.fromkeys(range(120, 2545))
        motion.angles = dict.fromkeys(motion.maps, 0)
        motion.rises = set(motion.maps)
        seen = [dict(count=n, frame=i*3) for n, i in ((0, 120), (17, 1320), (21, 1600), (24, 1878))]
        with patch.object(motion, 'movement', return_value='W'):
            moves, _, pending = motion.infer(seen)
            self.assertEqual([a for a, _, op, _ in moves if op == 'jump'], [1352, 1848, 1930])
            self.assertEqual(pending[0]['second'], 248.8)
            for start, end, op, key in moves:
                self.assertTrue(continuous(start, end))
                self.assertLessEqual(end-start, 18)
                if op == 'move':
                    self.assertFalse(any(start < b and end > a for a, b, _ in SPECIAL))
            motion.rises.clear()
            self.assertFalse(any(op == 'jump' for _, _, op, _ in motion.infer(seen)[0]))
            del motion.maps[1550]
            with self.assertRaisesRegex(ValueError, '不完整'):
                motion.infer(seen)

    def test_passage_requires_local_form_receipt_and_stable_progress(self):
        motion = CaveMotion()
        states = motion.hud.states = {k: np.zeros(7000, bool) for k in ('normal', 'small', 'air_icon')}
        states['small'][4389-FIRST:4408-FIRST] = True
        counts = [dict(count=17, frame=3961), dict(count=21, frame=4694)]
        change = dict(action='shrink', before=4309, confirmed=4329)
        with patch.object(motion, 'movement', return_value='W') as key:
            self.assertEqual(motion.passages(counts, [change]), [(1463, 1469, 'passage', 'W')])
            self.assertFalse(motion.passages(counts, []))
            self.assertFalse(motion.passages(counts, [dict(change, before=3900)]))
            self.assertFalse(motion.passages(counts, [dict(change, confirmed=4389)]))
            self.assertFalse(motion.passages(counts, [change, dict(action='restore', before=4400, confirmed=4420)]))
            self.assertFalse(motion.passages([counts[0], dict(count=21, frame=4407)], [change]))
            self.assertFalse(motion.passages([dict(count=17, frame=4390), counts[1]], [change]))
            states['air_icon'][4399-FIRST] = True
            self.assertFalse(motion.passages(counts, [change]))
            states['air_icon'][:] = False
            key.return_value = 'A'
            self.assertFalse(motion.passages(counts, [change]))
            key.return_value = 'W'
            states['small'][4399-FIRST] = False
            self.assertFalse(motion.passages(counts, [change]))

    def test_landmarks_can_shift_but_must_be_distinct(self):
        left, right, _ = np.random.default_rng(23).integers(0, 255, (3, 60, 120), np.uint8)
        shifted = np.roll(left, 5, axis=0)
        shifted[:, 48:72] = 0
        self.assertTrue(match_scene(shifted, left))
        self.assertFalse(match_scene(shifted, left, aligned=True))
        self.assertTrue(match_scene(np.roll(left, 1, axis=0), left, aligned=True))
        self.assertFalse(match_scene(right, left))
        self.assertFalse(match_scene(left, np.zeros_like(left)))

    def test_simulated_jump_and_release_need_two_new_frames_at_each_end(self):
        left, right, other = np.random.default_rng(23).integers(0, 255, (3, 60, 120), np.uint8)
        a, b, c = np.eye(3)
        frames = dict.fromkeys(range(29, 50), (other, c))
        for i in (29, 30, 31):
            frames[i] = left, a
        for i in (47, 48, 49):
            frames[i] = right, b
        step = simulate(frames, 10, 16, 'jump', 'W')
        self.assertEqual(step, dict(press_frame=31, release_frame=49, hold_ms=600,
                                    direction='W', tap='SPACE'))
        frames[49] = right, c
        with self.assertRaises(ValueError):
            simulate(frames, 10, 16, 'move', 'A')
        frames[49] = right, b
        del frames[31]
        with self.assertRaises(ValueError):
            simulate(frames, 10, 16, 'move', 'W')

    def test_identical_or_early_arrival_cannot_pass(self):
        left, right = np.random.default_rng(61).integers(0, 255, (2, 60, 120), np.uint8)
        v, w = np.eye(2)
        frames = dict.fromkeys(range(29, 50), (left, v))
        with self.assertRaisesRegex(ValueError, '冲突'):
            simulate(frames, 10, 16, 'move', 'W')
        for i in range(33, 50):
            frames[i] = right, w
        with self.assertRaisesRegex(ValueError, '提前'):
            simulate(frames, 10, 16, 'move', 'W')

    def test_report_requires_both_count_passes(self):
        rows = [dict(count=n, frame=i*15) for i, n in enumerate(COUNTS)]
        with self.assertRaisesRegex(ValueError, '40/40'):
            action_report(CaveMotion(), rows, rows[:-1])

    def test_manual_confirmation_frames_cover_all_checkpoints_in_order(self):
        frames = REPLAY['confirmed_frames']
        self.assertEqual(set(frames), set(map(str, COUNTS)))
        ordered = [frames[str(c)] for c in COUNTS]
        self.assertTrue(all(type(f) is int and 0 <= f < 7746 for f in ordered))
        self.assertTrue(all(a < b for a, b in zip(ordered, ordered[1:])))
        self.assertEqual([frames[str(c)] for c in (0, 17, 40)], [365, 3961, 7634])

    def test_rejected_walk_only_keeps_independently_verified_original_windows(self):
        views = np.random.default_rng(811).integers(0, 255, (5, 60, 120), np.uint8)
        start, mid, later, end, other = zip(views, np.eye(5))
        frames = dict.fromkeys(range(29, 86), other)
        for i, view in ((30, start), (48, mid), (66, later), (84, end)):
            frames[i-1] = frames[i] = frames[i+1] = view
        counts = [dict(count=n, frame=i*60) for i, n in enumerate(COUNTS)]
        move = (10, 28, 'move', 'A')
        clips, errors = verify_clips(frames, [move], counts)
        self.assertEqual(len(clips), 1)
        self.assertFalse(errors)
        self.assertNotIn('split_from', clips[0])
        # 中段和合并段都提前遇到终点，前后两个窗口仍可独立核对。
        frames[52] = frames[53] = end
        frames[55] = frames[56] = later
        clips, errors = verify_clips(frames, [move], counts)
        self.assertEqual([(c['press_frame'], c['release_frame'], c['target']) for c in clips],
                         [(31, 49, 3), (67, 85, 6)])
        self.assertTrue(all(c['direction'] == 'A' and c['split_from'] == 1 for c in clips))
        self.assertIn('提前', errors[0]['reason'])
        self.assertEqual(['reason' in r for r in errors[0]['parts']], [False, True, False])
        for kind in ('jump', 'climb'):
            clips, errors = verify_clips(frames, [(10, 28, kind, 'W')], counts)
            self.assertFalse(clips)
            self.assertNotIn('parts', errors[0])
        del frames[46]
        clips, errors = verify_clips(frames, [move], counts)
        self.assertFalse(clips)
        self.assertIn('缺少第 46 帧', errors[0]['reason'])
        self.assertNotIn('parts', errors[0])

    def test_manual_only_lists_isolated_simulated_inputs(self):
        clips = REPLAY['simulated_keys']
        cursor = 0
        for start, stop, direction_key, tap in clips:
            self.assertGreaterEqual(start, cursor)
            self.assertTrue(0 < stop-start <= 54)
            self.assertTrue(continuous(start/3, stop/3))
            self.assertIn(direction_key, ('W', 'A', 'S', 'D'))
            self.assertIn(tap, (None, 'SPACE'))
            cursor = stop
        self.assertEqual([row[0] for row in clips if row[3]], [4057, 5545, 7465])
