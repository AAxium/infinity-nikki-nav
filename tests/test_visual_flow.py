import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from examples.build_flows import make
from start_flow import Live, Replay, main, record, run
from tasks.visual_flow import (
    compile_steps,
    daily_steps,
    execute,
    image,
    load_profile,
    read_daily,
)
from tools.mark_flow import save_marks


class VisualFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        for name in ('route', 'daily'):
            make(cls.root / name, daily=name == 'daily')

    def setUp(self):
        self.config, self.markers = load_profile(self.root / 'route/profile.json')
        self.daily, self.dm = load_profile(self.root / 'daily/profile.json')
        self.data = read_daily(self.daily['daily'], self.dm, image(self.root / 'daily/frames/000.png'))
        self.device = Replay(self.root / 'route/frames')

    def test_replay(self):
        run(self.config, self.markers, self.device, Mock())
        self.assertEqual([s['action'] for s in self.device.sent], ['move', 'jump', 'glide', 'ability'])
        self.assertEqual([s.get('key') for s in self.device.sent], [None, 'SPACE', 'SPACE', '3'])
        daily = Replay(self.root / 'daily/frames')
        run(self.daily, self.dm, daily, Mock())
        self.assertEqual([s['action'] for s in daily.sent], ['click', 'key', 'click'])
        self.assertIn('balance/7', daily.sent[-1]['after'])
        self.assertIn('count/4', daily.sent[-1]['before'])

    def test_unseen_last_step_no_input(self):
        self.config['route'][-1]['after'] = ['missing']
        with self.assertRaises(ValueError):
            run(self.config, self.markers, self.device, Mock())
        self.assertEqual(self.device.sent, [])

    def test_ability_already_active(self):
        steps = compile_steps(self.config['route'][-1:], self.markers, self.config['bindings'])
        self.device.frame = lambda: image(self.root / 'route/frames/019.png')
        execute(steps, self.markers, self.device, Mock())
        self.assertEqual(self.device.sent, [])

    def test_turn_needs_bounded_delta_and_new_landmark(self):
        step = dict(self.config['route'][0], action='turn', direction='', dx=36)
        for invalid in (0, 73, -73, True, 2.5, None):
            with self.assertRaises(ValueError):
                compile_steps([dict(step, dx=invalid)], self.markers, {})
        for change in [dict(direction='W'), dict(dy=1)]:
            with self.assertRaises(ValueError):
                compile_steps([dict(step, **change)], self.markers, {})
        self.markers.regions['alias'] = self.markers.regions[step['before'][0]]
        with self.assertRaisesRegex(ValueError, '地标'):
            compile_steps([dict(step, after=['alias'])], self.markers, {})
        self.device.frames = iter([self.root / 'route/frames/000.png'] * 12)
        with self.assertRaises(TimeoutError):
            execute(compile_steps([dict(step, timeout=.2)], self.markers, {}), self.markers,
                    self.device, Mock())
        self.assertEqual([s['dx'] for s in self.device.sent], [36])

    def test_missed_ledge_stops_movement(self):
        self.config['route'][0]['timeout'] = 0.2
        self.device.frames = iter([self.root / 'route/frames/000.png'] * 10)
        self.device.release = Mock()
        with self.assertRaises(TimeoutError):
            run(self.config, self.markers, self.device, Mock())
        self.assertEqual(len(self.device.sent), 1)
        self.device.release.assert_called()

    def test_ambiguous_wish(self):
        self.daily['daily']['rows'][1]['score'] = self.data['wishes'][0]
        with self.assertRaisesRegex(ValueError, '不唯一'):
            read_daily(self.daily['daily'], self.dm, image(self.root / 'daily/frames/000.png'))

    def test_no_reserve_when_already_at_target(self):
        self.data['score'] = 500
        steps = daily_steps(self.data, self.daily['recipes'])
        self.assertEqual(len(steps), 1)
        self.assertIn('cost/80', steps[0]['before'])
        self.assertIn('count/8', steps[0]['before'])
        self.assertIn('balance/7', steps[0]['after'])

    def test_missing_quantity_never_confirms(self):
        daily = Replay(self.root / 'daily/frames')
        self.dm.regions['count/1'] = self.dm.regions['count/4']
        with self.assertRaises(ValueError):
            run(self.daily, self.dm, daily, Mock())
        self.assertEqual(daily.sent, [])

    def test_no_second_click_when_balance_unconfirmed(self):
        daily = Replay(self.root / 'daily/frames')
        frames = [daily.frame() for _ in range(6)]
        for frame in frames[4:]:
            frame[self.dm.regions['balance/47'][0]] = 0
            old, patch, _ = self.dm.regions['balance/87']
            frame[old] = patch
        daily.frame = Mock(side_effect=frames)
        with self.assertRaises(ValueError):
            run(self.daily, self.dm, daily, Mock())
        self.assertEqual(len(daily.sent), 1)

    def test_cannot_use_demo_live(self):
        with patch('start_flow.Live') as live, patch('sys.stderr'):
            self.assertEqual(main([str(self.root / 'daily/profile.json'), '--live-daily']), 2)
            live.assert_not_called()

    def test_focus_change(self):
        capture = Mock()
        info = capture.locator.locate.return_value
        info.is_foreground = True
        guard = Mock(is_stopped=False)
        with patch('start_flow.Win32KeyboardDriver') as keyboard:
            live = Live(capture, guard)
            info.is_foreground = False
            with self.assertRaises(RuntimeError):
                live.send({'action': 'jump'})
            keyboard.return_value.release_all.assert_called()
            keyboard.return_value.tap_key.assert_not_called()

    def test_recorded_directory_preserves_gaps(self):
        import json
        from tools.locate_pursuit import frames
        folder = self.root / 'sample-gaps'
        folder.mkdir()
        png = (self.root / 'route/frames/000.png').read_bytes()
        for i in range(4):
            (folder / f'{i:05d}.png').write_bytes(png)
        timing = folder / 'timestamps.json'
        timing.write_text(json.dumps([0, .05, .51, 2.5]))
        self.assertEqual([t for t, _ in frames(folder, 0, None, 2)], [0, .51, 2.5])
        timing.write_text(json.dumps([0, .05, .01, 2.5]))
        with self.assertRaisesRegex(ValueError, '时间记录'):
            list(frames(folder, 0, None, 2))

    def test_record_stop_and_no_overwrite(self):
        capture, guard = Mock(), Mock(is_stopped=False)
        capture.capture.return_value.norm_bgr = image(self.root / 'route/frames/000.png')
        guard.estop_event.wait.side_effect = lambda _: setattr(guard, 'is_stopped', True)
        directory = self.root / 'recording'
        self.assertEqual(record(directory, capture, guard, 1), 1)
        self.assertTrue((Replay(directory).frame() == capture.capture.return_value.norm_bgr).all())
        with self.assertRaises(FileExistsError):
            record(directory, capture, guard, 1)

    def test_calibration_round_trip(self):
        path = self.root / 'scan.json'
        snap = self.root / 'daily/frames/000.png'
        boxes = {
            name: self.daily['markers'][name][1:]
            for name in ['score', 'balance/87', '0', '1', '2', '3', '4', '5']
        }
        save_marks(path, snap, boxes, self.data)
        profile, markers = load_profile(path)
        self.assertEqual(read_daily(profile['daily'], markers, image(snap)), self.data)
        with self.assertRaises(ValueError):
            save_marks(path, snap, boxes, self.data)
        self.assertEqual(json.loads(path.read_text(encoding='utf8')), profile)
