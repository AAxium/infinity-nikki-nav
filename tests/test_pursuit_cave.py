from pathlib import Path
from queue import SimpleQueue
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from start_gui import run_pursuit_session
from tasks.pursuit_cave import AREA, COUNTS, GROUPS, ROUTE, CaveProgress, anchors, follow
from tools.calibrate_sections import add_video_steps
from tools.replay_cave import run, sampling_report


class CaveTest(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(423)
        self.counters = rng.integers(0, 255, (len(COUNTS), 45, 80, 3), dtype=np.uint8)
        self.panels = rng.integers(0, 255, (len(COUNTS), 73, 86, 3), dtype=np.uint8)
        self.guide = CaveProgress(self.counters, self.panels)

    def see(self, count, timestamp, panel=None):
        return self.guide.observe(self.counters[COUNTS.index(count)],
                                  self.panels[COUNTS.index(count if panel is None else panel)], timestamp)

    def test_all_twelve_groups_are_confirmed_before_finish(self):
        self.assertEqual(ROUTE['section_totals'], [10, 17, 13])
        self.assertEqual(COUNTS, (0, 3, 6, 10, 14, 17, 21, 24, 27, 30, 34, 37, 40))
        self.assertEqual(anchors()[9], 226 * 30)
        self.assertEqual(anchors()[10], 237 * 30)
        self.assertGreater(GROUPS[9]['near'], 235)
        for i, count in enumerate(COUNTS):
            self.assertIsNone(self.see(count, i))
            message = self.see(count, i + .1)
            self.assertIn(f'{count}/40', message)
            if i < len(GROUPS):
                self.assertIn(GROUPS[i]['scene'], message)
            if count == 27:
                self.assertIn('落到对岸', message)
                self.assertIn('第一张织梦网', message)
            if count == 30:
                self.assertIn('第二张织梦网', message)
                self.assertIn('先调查', message)
                self.assertIn('到炮台后变小', message)
            if count == 34:
                self.assertIn('下方织梦网', message)
                self.assertNotIn('恢复原身', message)
            if count == 37:
                self.assertIn('落地后恢复原身', message)
        self.assertIsNone(self.see(40, 13))

    def test_no_progress_on_skip_mismatch_same_frame_or_delayed_receipt(self):
        for n, t, panel in ((3, 0, 3), (3, .1, 3), (0, .2, 0), (0, .3, 3),
                            (0, .4, 0), (0, .4, 0), (0, 2, 0)):
            self.assertIsNone(self.see(n, t, panel))
        self.assertIn('洞口斜坡', self.see(0, 2.1))
        for i in range(5):
            self.assertIsNone(self.see(6, 2.2 + .1*i))
        self.assertIsNone(self.see(3, 2.8))
        self.assertIn('石道', self.see(3, 2.9))

    def test_finish_accepts_exactly_twelve_frames_but_rejects_a_longer_gap(self):
        for count in COUNTS[:-1]:
            self.assertTrue(self.guide.milestones.update(count))
        self.assertIsNone(self.see(40, 7625/30))
        self.assertIsNone(self.see(40, 7638/30))
        self.assertEqual(self.guide.milestones.confirmed, 37)
        self.assertIn('40/40', self.see(40, 7650/30))

    def test_conflicting_or_outdated_templates_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cave.npz'
            with self.assertRaisesRegex(ValueError, '缺少'):
                CaveProgress.load(path)
            np.savez(path, counters=self.counters, panels=self.panels, frames=anchors()[::-1])
            with self.assertRaisesRegex(ValueError, '更新'):
                CaveProgress.load(path)
            self.counters[9] = self.counters[8]
            with self.assertRaisesRegex(ValueError, '冲突'):
                CaveProgress(self.counters, self.panels)

    def test_gui_does_not_connect_input_devices_or_run_a_valley_route(self):
        messages, stop = SimpleQueue(), Mock()
        stop.wait.return_value = False
        with (patch('sys.platform', 'win32'), patch('core.safety.SafetyGuard') as guard,
              patch('core.input_ctrl.GameWindowLocator'), patch('core.input_ctrl.Win32BitBltCapture'),
              patch('start_flow.Live') as live, patch('tasks.pursuit_trial.run_trial') as valley,
              patch.object(CaveProgress, 'load', return_value=self.guide), patch('tasks.pursuit_cave.follow') as watch):
            guard.return_value.__enter__.return_value.is_stopped = False
            run_pursuit_session(None, stop, messages, 'cave')
            watch.assert_called_once()
            live.assert_not_called()
            valley.assert_not_called()

    def test_focus_loss_and_stop_cancel_before_capture(self):
        capture, guard, stop = Mock(), Mock(), Mock()
        guard.is_stopped = False
        guard.poll_once.return_value = False
        stop.is_set.return_value = True
        with self.assertRaisesRegex(RuntimeError, '已停止'):
            follow(self.guide, capture, guard, stop, Mock())
        stop.is_set.return_value = False
        capture.locator.locate.return_value.is_foreground = False
        with self.assertRaisesRegex(RuntimeError, '失焦'):
            follow(self.guide, capture, guard, stop, Mock())
        capture.capture.assert_not_called()

    def test_tail_sampling_counts_capture_time_and_stays_interruptible(self):
        for target, elapsed, delay in ((37, .065, .08), (40, .065, .035), (40, .2, .01)):
            with self.subTest(target=target, elapsed=elapsed):
                progress, capture, guard, stop = Mock(), Mock(), Mock(), Mock()
                progress.milestones.expected = target
                progress.observe.return_value = None
                guard.is_stopped = False
                guard.poll_once.return_value = False
                stop.is_set.side_effect = [False, True]
                window = capture.locator.locate.return_value
                window.is_foreground = True
                frame = capture.capture.return_value
                frame.is_foreground = True
                frame.client_rect = window.client_rect
                frame.raw_size = (960, 540)
                frame.norm_bgr = np.zeros((540, 960, 3), np.uint8)
                with patch('tasks.pursuit_cave.time.monotonic', side_effect=[0, 0, 0, elapsed, 1]):
                    with self.assertRaisesRegex(RuntimeError, '已停止'):
                        follow(progress, capture, guard, stop, Mock())
                self.assertAlmostEqual(stop.wait.call_args.args[0], delay)
                capture.capture.assert_called_once()

    def test_sampling_excludes_reference_frames_and_preserves_clock_across_gaps(self):
        # 360 是模板帧。相位 0 只有 363 一帧，不能借用模板或其他相位的读数。
        data = {i: (self.counters[0], self.panels[0]) for i in (360, 361, 362, 363, 364, 377)}
        rows = sampling_report(self.counters, self.panels, data, 30, strides=(3,))
        self.assertEqual([r['phase'] for r in rows], [0, 1, 2])
        self.assertEqual([r['confirmed'] for r in rows], [None, 0, None])
        self.assertEqual([r['missing'] for r in rows], [0, 3, 0])
        self.assertEqual(rows[1]['frames'], [364])

    def test_sampling_keeps_the_last_part_of_the_recording(self):
        data = {}
        for i, count in enumerate(COUNTS):
            first = 7663 if count == 40 else 361 + 540*i
            for j in (first, first+3):
                data[j] = (self.counters[i], self.panels[i])
        rows = sampling_report(self.counters, self.panels, data, 30, strides=(3,))
        self.assertEqual(rows[1]['confirmed'], 40)
        self.assertIsNone(rows[1]['missing'])
        self.assertEqual(rows[1]['frames'][-1], 7666)

    def test_wrong_video_does_not_create_templates(self):
        with patch('tools.replay_cave.cv2.VideoCapture') as cap:
            cap.return_value.isOpened.return_value = True
            with self.assertRaisesRegex(ValueError, 'P3'):
                run(Path('BV1mBDYBAELq_p4.mp4'))
            cap.return_value.release.assert_called_once()

    def test_ropes_and_ground_motion_cannot_become_jump_commands(self):
        import json
        events = json.loads(Path('routes/pursuit_cues.json').read_text('utf8'))[AREA]['events']
        allowed = []
        for i, (kind, start, end) in enumerate(events, 1):
            spec = dict(area=AREA, landmarks=['a', 'b'], sections=[{'steps': []}])
            report = dict(draft=True, area=AREA, source='BV1mBDYBAELq_p3.mp4',
                          events=[dict(id=1, kind=kind, start=start, end=end)])
            try:
                add_video_steps(spec, report, [(1, 'steps', 'a', 'b', 1, 'jump', 'W')])
            except ValueError as exc:
                self.assertIn('不能作为主动输入', str(exc))
                self.assertFalse(spec['sections'][0]['steps'])
            else:
                allowed.append(i)
        # 14 紧随岩缝漂浮，不能重复起跳。21 的原候选与 HUD 起跳时间有冲突。
        self.assertEqual(allowed, [10, 13, 16, 22])
