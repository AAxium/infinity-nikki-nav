"""运动日志连续性及采集时限回归。"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import start_nav
from core.app import AppRuntimeConfig, AutonomousCollectorApp
from core.contracts import ConfidenceLevel, PoseEstimate, WorldCoord
from tools.analyze_live_trace import analyze_trace_records


class MovementTraceTests(unittest.TestCase):
    def record(self, samples, limit=8192):
        app = AutonomousCollectorApp(AppRuntimeConfig(dry_run=False, trace_max_bytes=limit))
        app._trace_fp = StringIO()
        with patch('core.app.time.monotonic', side_effect=[t for t, _ in samples]):
            for t, region in samples:
                pose = PoseEstimate(WorldCoord(region, (t - 10) * 4, 0), 0, ConfidenceLevel.HIGH) if region else None
                snap = SimpleNamespace(pose=pose, state=SimpleNamespace(value='NAVIGATING'),
                                       active_target_id='花', collections_succeeded=0)
                app._record_movement_trace(snap, 0.05)
        return [json.loads(line) for line in app._trace_fp.getvalue().splitlines()]

    def test_elapsed_time_and_interpolation(self):
        rows = self.record([(10, 'a'), (11, 'a'), (12.5, 'a')])
        self.assertEqual([r['ts'] for r in rows], [0, 1, 2.5])
        self.assertEqual([r['displacement_2s'] for r in rows], [None, None, 8])
        self.assertEqual(analyze_trace_records(rows)['valid_displacement_samples'], 1)

    def test_reset_on_loss_region_change_or_gap(self):
        for samples in [[(10, 'a'), (11, None), (12, 'a')],
                        [(10, 'a'), (11, 'a'), (12, 'b')],
                        [(10, 'a'), (13, 'a')]]:
            self.assertIsNone(self.record(samples)[-1]['displacement_2s'])

    def test_byte_limit_never_splits_record(self):
        self.assertEqual(self.record([(10, 'a')], limit=10), [])

    def test_no_false_flip_across_pause_or_invalid_window(self):
        rows = [dict(ts=0, state='NAVIGATING', steer_dx=2, displacement_2s=None),
                dict(ts=1, state='PAUSED', steer_dx=-2),
                dict(ts=2, state='NAVIGATING', steer_dx=-2, displacement_2s=2, forward_held=True)]
        report = analyze_trace_records(rows)
        self.assertEqual(report['steer_sign_flips'], 0)
        self.assertEqual(report['effective_run_ratio'], 1)
        self.assertIsNone(analyze_trace_records(rows[:1])['effective_run_ratio'])
        with self.assertRaises(ValueError):
            analyze_trace_records(rows[::-1])

    def test_deadline_stops_before_next_tick(self):
        out = StringIO()
        with patch('start_nav.time') as clock, redirect_stdout(out):
            clock.monotonic.side_effect = [10, 10, 10.5, 11, 11]
            start_nav.main(['--dry-run', '--max-seconds', '1'])
        result = json.loads(out.getvalue())
        self.assertEqual(result['exit_reason'], 'TIME_LIMIT')
        self.assertEqual(result['state'], 'ABORTED_SAFE')
        self.assertEqual(result['wall_elapsed_sec'], 1)

    def test_invalid_limits(self):
        for limit in ('-1', 'inf', 'nan'):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                start_nav.main(['--dry-run', '--max-seconds', limit])
