"""独立安装、桌面任务与采集工具回归测试。"""
from pathlib import Path
from queue import SimpleQueue
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import Mock

from core.input_ctrl import CaptureError
from start_gui import run_session, MODES
from tools.analyze_live_trace import analyze_trace_records
from tools.capture_dataset import grab_once


ROOT = Path(__file__).resolve().parents[1]


class StandaloneTest(unittest.TestCase):
    def test_dependencies(self):
        for path in ROOT.glob('requirements*.txt'):
            self.assertNotIn('ok-script', path.read_text(encoding='utf-8').lower())

    def test_desktop_demo_and_stop(self):
        for stopped, expected in [(False, 'goal_completed'), (True, 'USER_STOP')]:
            stop = Event()
            if stopped:
                stop.set()
            messages = SimpleQueue()
            run_session('starlight_pursuit=2', MODES[0], False, stop, messages)
            results = list(iter(messages.get_nowait, None))
            self.assertIn(expected, results[-1])

    def test_no_live_fallback_without_learning_input(self):
        result = subprocess.run([sys.executable, 'start_nav.py', '--learn-only'],
                                cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b'--learn-only', result.stderr)

    def test_capture_retry_and_raw_resolution(self):
        capture = Mock()
        packet = Mock()
        capture.capture.side_effect = [CaptureError('window_not_foreground'), packet]
        frame, err = grab_once(capture, delay=0)
        self.assertIs(frame, packet.raw_bgr)
        self.assertIsNone(err)
        capture.capture.side_effect = CaptureError('window_not_found')
        self.assertIsNone(grab_once(capture, retries=1)[0])

    def test_trace_segments_and_stage_entries(self):
        rows = [
            dict(ts=i, state=state, active_target_id=target, steer_dx=dx, recovery_stage=stage)
            for i, (state, target, dx, stage) in enumerate([
                ('NAVIGATING', 'a', 3, 'NONE'),
                ('NAVIGATING', 'b', -4, 'NONE'),
                ('RECOVERING_STUCK', 'b', 0, 'TIER1_JUMP'),
                ('RECOVERING_STUCK', 'b', 0, 'TIER1_JUMP'),
                ('NAVIGATING', 'b', 3, 'NONE'),
                ('NAVIGATING', 'b', -3, 'NONE'),
            ])
        ]
        report = analyze_trace_records(rows)
        self.assertEqual(report['steer_sign_flips'], 1)
        self.assertEqual(report['recovery_stage_counts'], {'TIER1_JUMP': 2})
        self.assertEqual(report['recovery_stage_entries'], {'TIER1_JUMP': 1})
