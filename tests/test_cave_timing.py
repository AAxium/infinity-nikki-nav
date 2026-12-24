"""起止画面的时间诊断只使用离线采样。"""
from unittest import TestCase
from unittest.mock import Mock

from tasks.pursuit_cave import REPLAY
from tools.cave_timing import _guard_start, _outside, _scan, timing_checks, timing_report


class TimingTests(TestCase):
    def test_guard_uses_only_previous_reference_frames_and_requires_consecutive_hits(self):
        samples = {i: i for i in range(45, 61)}
        gates = Mock()
        gates.matches.side_effect = lambda i, _: i in (48, 54, 57, 58, 59)
        self.assertFalse(_guard_start(samples, gates, 60))
        self.assertEqual([call.args[0] for call in gates.matches.call_args_list], [48, 51, 54])
        gates.matches.side_effect = lambda i, _: i in (51, 54)
        self.assertTrue(_guard_start(samples, gates, 60))
        del samples[51]
        with self.assertRaises(ValueError):
            _guard_start(samples, gates, 60)

    def test_scan_reports_conflicts_missed_or_premature_landmarks_without_shifting_clock(self):
        def scan(start, end):
            return _scan(60, 78, start, end, 3, 1)

        self.assertEqual(scan({58, 61}, {76, 79}), 'V')
        self.assertEqual(scan({58, 61}, {61, 76, 79}), 'X')
        self.assertEqual(scan({49, 52, 58, 61}, {76, 79}), 'E')
        self.assertEqual(scan({61, 64}, {76, 79}), 'L')
        self.assertEqual(scan({55, 61}, {76, 79}), 'B')
        self.assertEqual(scan({58, 61}, {73, 79}), 'N')
        self.assertEqual(scan({58, 61}, {70, 73, 76, 79}), 'P')
        self.assertEqual(scan({58, 61}, {79, 82}), 'D')
        self.assertEqual(_scan(60, 78, {55,61}, {73,79}, 6, 1), 'V')

    def test_outside_needs_an_unbroken_pair_outside_both_margins(self):
        self.assertEqual(_outside({40, 43, 46, 49, 90, 91, 93, 94, 100}, 60, 78), [43, 46, 94])
        self.assertEqual(_outside({45, 48, 90, 93}, 60, 78), [])

    def test_strict_guard_uses_its_own_negative_evidence_even_when_it_fails(self):
        row = dict(strides={'3': 'VV'}, aligned='BB', guard_start=True, outside_start=[10],
                   outside_aligned=[], outside_end=[100])
        report = {'1': row, '2': dict(row, guard_start=False), '3': dict(row, aligned='VV', outside_end=[])}
        self.assertEqual(timing_checks(report), {'1': 'BBT', '2': 'VVST', '3': 'VV'})
        self.assertEqual(timing_report({}, []), {})
        with self.assertRaises(ValueError):
            timing_report({60: None}, [{}])

    def test_manual_lists_all_timing_checks_but_separates_ropes_and_one_phase_directions(self):
        checks = REPLAY['timing_checks']
        self.assertEqual(set(checks), {str(c[0]) for c in REPLAY['simulated_keys']})
        for s in checks.values():
            self.assertRegex(s, r'^[VXEBNLDP]{2}S?T?$')
        self.assertEqual(sum(s.startswith('VV') for s in checks.values()), 25)
        passed = [key for key, s in checks.items() if s == 'VV' and REPLAY['direction_support'].get(key, 0) >= 2]
        self.assertEqual(len(passed), 18)
        self.assertNotIn('5689', passed)
