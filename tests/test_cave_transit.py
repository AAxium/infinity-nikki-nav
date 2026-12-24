"""独立构造 P3 画面和计数，不读取游戏或本地原片。"""
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from tasks.pursuit_cave import REPLAY
from tasks.pursuit_cave_hud import FIRST
from tools.cave_directions import _compare, _units, direction_report
from tools.cave_transit import MARKS, transit_report


class TransitTest(TestCase):
    def setUp(self):
        self.counts = [dict(count=int(k), frame=v) for k, v in REPLAY['confirmed_frames'].items()]
        self.hud = dict(jump_simulation=dict(taps=[
            dict(press_frame=3870, receipt_frame=3890), dict(press_frame=5789, receipt_frame=5814)]),
            cannon=[dict(action='investigate', before=6934, confirmed=6959),
                    dict(action='fire', before=7031, confirmed=7067)])
        self.states = {k: np.zeros(7300, bool) for k in ('jump_ready', 'air_icon', 'floating', 'small')}
        self.states['jump_ready'][:] = True
        rng = np.random.default_rng(2026)
        images = rng.integers(0, 255, (9, 60, 120), np.uint8)
        maps = np.eye(9)
        self.samples = dict.fromkeys(range(FIRST, 7648), (images[-1], maps[-1]))
        for n, (frame, key, _) in enumerate(MARKS.values()):
            for i in range(frame-2, frame+3):
                self.samples[i] = images[n], maps[n]
                self.states[key][i-FIRST] = True

    def run_report(self):
        return transit_report(self.samples, self.states, self.counts, self.hud)

    def test_wait_needs_both_phases_and_never_emits_keys(self):
        report = self.run_report()
        self.assertEqual(report['rejected'], [])
        self.assertEqual(report['phases']['bow'], [3652, 3653])
        self.assertEqual([w['action'] for w in report['waits']], ['wait', 'wait'])
        self.assertEqual(set(report['frames']), set(MARKS))
        self.assertEqual(set(REPLAY['transit_frames']), set(MARKS))
        del self.samples[3653]
        result = self.run_report()
        self.assertNotIn('bow', result['frames'])
        self.assertNotIn('pier', result['frames'])
        self.assertEqual([w['start'] for w in result['waits']], ['cloud'])

    def test_missing_frame_airborne_and_repeated_terrain_stop_the_wait(self):
        self.states['air_icon'][3750-FIRST] = True
        self.assertNotIn('bow', self.run_report()['frames'])
        self.states['air_icon'][3750-FIRST] = False
        del self.samples[6555]
        self.assertNotIn('cloud', self.run_report()['frames'])
        for i in range(4000, 4006):
            self.samples[i] = self.samples[3651]
        self.assertNotIn('bow', self.run_report()['frames'])

    def test_state_map_and_count_all_required(self):
        self.states['floating'][:] = False
        self.samples[7114] = self.samples[7113][0], self.samples[7200][1]
        next(r for r in self.counts if r['count'] == 14)['frame'] = 3653
        report = self.run_report()
        self.assertEqual(set(report['frames']), {'cloud', 'web'})
        self.assertEqual(len(report['rejected']), 3)

    def test_no_crossing_cannon_gap_or_inventing_pond_jump(self):
        self.hud['cannon'].pop()
        self.hud['jump_simulation']['taps'].clear()
        self.assertEqual(set(self.run_report()['frames']), {'cloud', 'web'})
        self.assertFalse(any(a < 7092 and b > 6937 for a, b, *_ in REPLAY['simulated_keys']))


class DirectionTest(TestCase):
    def test_long_clip_uses_weakest_window_and_direction_conflicts_override_majority(self):
        clip = dict(action='move', start=20, end=21.2, direction='W', press_frame=601)
        units = list(_units([clip, dict(clip, action='climb')]))
        self.assertEqual([t for _, t in units], [200, 206])
        for left, middle, right, expected in (
                ('W', 'W', 'W', 3), (None, 'W', 'W', 2), (None, 'W', None, 1),
                ('A', 'W', 'W', 0), ('W', None, 'W', 0)):
            views = {i: Mock() for i in (-1, 0, 1)}
            for view, key in zip(views.values(), (left, middle, right)):
                view.movement.side_effect = ['W', key]
            self.assertEqual(_compare(units, views)['support'], {'601': expected})
        with self.assertRaises(ValueError):
            list(_units([dict(clip, end=20.8)]))

    def test_missing_video_stops_and_releases(self):
        with patch('tools.cave_directions.cv2.VideoCapture') as open_video:
            cap = open_video.return_value
            cap.grab.return_value = False
            with self.assertRaisesRegex(ValueError, '缺少'):
                direction_report('missing.mp4', [dict(action='move', start=20, end=20.6)])
            cap.release.assert_called_once()

    def test_manual_excludes_climbing_from_direction_scores(self):
        support = REPLAY['direction_support']
        ropes = [(a,b) for a,b,k in REPLAY['hud_events'] if k.startswith('rope')]
        expected = {str(a) for a, *_ in REPLAY['simulated_keys'] if not any(i <= a <= j for i,j in ropes)}
        self.assertEqual(set(support), expected)
        self.assertEqual([list(support.values()).count(n) for n in (1, 2, 3)], [9, 18, 27])
