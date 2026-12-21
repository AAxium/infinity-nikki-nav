import json
from pathlib import Path
from queue import SimpleQueue
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from start_flow import Live
from start_gui import run_pursuit_session
from tasks.pursuit_trial import DIGIT, FIRST_DIGIT, INVITE, MAP, NODES, OBJECTIVE, TOTAL, TrialViews, run_trial
from tools.calibrate_trial import add_ridge, build, extract
from tools.replay_valley import counter_frames
from tests.test_pursuit_camera import RidgeSimulator, make_map


class Device:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.clock = 0
        self.held = False
        self.events = []

    def frame(self):
        frame = next(self.frames)
        if isinstance(frame, Exception):
            raise frame
        return frame

    def now(self):
        return self.clock

    def pause(self):
        self.clock += .05

    def send(self, step):
        if self.held:
            raise AssertionError('上一动作尚未松键')
        self.events.append((step['action'], step['direction']))
        self.held = True

    def release(self):
        if self.held:
            self.events.append('release')
            self.held = False


def copy_box(target, source, box):
    x, y, w, h = box
    target[y:y+h, x:x+w] = source[y:y+h, x:x+w]


class TrialTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(2026)
        cls.frames = {}
        hud = rng.integers(0, 256, (540, 960, 3), dtype=np.uint8)
        for nodes in NODES.values():
            for name, node in nodes.items():
                frame = rng.integers(0, 256, hud.shape, dtype=np.uint8)
                for box in (OBJECTIVE, TOTAL):
                    copy_box(frame, hud, box)
                if node.count == 0:
                    copy_box(frame, hud, DIGIT)
                cls.frames[name] = frame
        copy_box(cls.frames['aligned'], cls.frames['three'], DIGIT)
        cls.frames['invite'] = hud
        cls.refs = {name: extract(name, f) for name, f in cls.frames.items()}
        cls.views = TrialViews(cls.refs)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_frames(self, *frames):
        self.device = Device(self.frames[f] if isinstance(f, str) else f for f in frames)
        return run_trial(self.views, self.device, lambda _: None, self.root)

    def test_same_device_releases_before_next_leg(self):
        result = self.run_frames('side', 'side', 'fence', 'fence', 'fence', 'lamp', 'lamp', 'lamp')
        self.assertIn('路灯', result)
        self.assertEqual(self.device.events, [('move', 'A'), 'release', ('move', 'W'), 'release'])
        report = json.loads(next(self.root.rglob('run.json')).read_text('utf8'))
        self.assertFalse(report['stopped'])
        self.assertIn('路灯', report['events'][-1]['message'])
        self.assertFalse(list(self.root.rglob('*.png')))

    def test_resume_and_stop_at_unconnected_node(self):
        self.run_frames('fence', 'fence', 'lamp', 'lamp', 'lamp')
        self.assertEqual(self.device.events, [('move', 'W'), 'release'])
        self.run_frames('slope', 'slope')
        self.assertEqual(self.device.events, [])

    def test_valley_legs_never_cross_the_gap(self):
        self.run_frames('takeoff', 'takeoff', 'net', 'net', 'net')
        self.assertEqual(self.device.events, [('jump', 'W'), 'release'])
        self.run_frames('platform', 'platform', 'three', 'three', 'three')
        self.assertEqual(self.device.events, [('move', 'W'), 'release'])

    def test_ridge_requires_aligned_start_and_stops_at_six(self):
        self.run_frames('three', 'three')
        self.assertEqual(self.device.events, [])
        with self.assertRaisesRegex(ValueError, '两帧'):
            self.run_frames('aligned', 'three')
        self.assertEqual(self.device.events, [])
        result = self.run_frames('aligned', 'aligned', 'six', 'six', 'six')
        self.assertIn('岩台六颗', result)
        self.assertEqual(self.device.events, [('jump', 'W'), 'release'])

    def ridge_scenes(self):
        frames = {k: v.copy() for k, v in self.frames.items()}
        copy_box(frames['three'], make_map(114, (2, 4)), MAP)
        copy_box(frames['aligned'], make_map(65), MAP)
        views = TrialViews({k: extract(k, f) for k, f in frames.items()})
        return views, frames

    def test_chain_only_runs_in_explicit_ridge_mode(self):
        views, frames = self.ridge_scenes()
        device = RidgeSimulator(frames)
        result = run_trial(views, device, lambda _: None, self.root, ridge=True)
        self.assertIn('岩台六颗', result)
        actions = [step['action'] for step in device.events]
        self.assertEqual(actions[0], 'move')
        self.assertIn('turn', actions)
        self.assertEqual(actions[-2:], ['move', 'jump'])
        self.assertFalse(device.walking)
        for start in ('three', 'aligned', 'six'):
            device = RidgeSimulator(frames, start)
            result = run_trial(views, device, lambda _: None, self.root, ridge=True)
            self.assertIn('岩台六颗', result)
            self.assertEqual(sum(s['action'] == 'jump' for s in device.events), int(start != 'six'))
        device = RidgeSimulator(frames)
        result = run_trial(views, device, lambda _: None, self.root)
        self.assertIn('第一组三颗', result)
        self.assertEqual(len(device.events), 1)

    def test_ridge_aborts_on_interruption_before_walking(self):
        views, frames = self.ridge_scenes()
        for box, expected in [(INVITE, '联机邀请'), (DIGIT, '计数意外归零'), (FIRST_DIGIT, '三颗计数'),
                              (MAP, '小地图地标')]:
            with self.subTest(box=box):
                blocked = frames['three'].copy()
                copy_box(blocked, frames['invite'], box)
                device = RidgeSimulator(frames, 'three', blocked)
                with self.assertRaisesRegex(ValueError, expected):
                    run_trial(views, device, lambda _: None, self.root, ridge=True)
                self.assertEqual([event['action'] for event in device.events], ['turn'])
        device = RidgeSimulator(frames, 'takeoff')
        with self.assertRaisesRegex(ValueError, '起点'):
            run_trial(views, device, lambda _: None, self.root, ridge=True)
        self.assertFalse(device.events)

    def test_ridge_requires_both_counters_map_crystals_and_terrain(self):
        node = NODES['valley-ridge']['aligned']
        for box in (DIGIT, FIRST_DIGIT, MAP, node.landmark, node.terrain):
            with self.subTest(box=box):
                frame = self.frames['aligned'].copy()
                copy_box(frame, self.frames['six'], box)
                with self.assertRaisesRegex(ValueError, '未匹配'):
                    self.run_frames(frame)
                self.assertEqual(self.device.events, [])

    def test_ridge_total_alone_releases_but_does_not_confirm(self):
        wrong = self.frames['six'].copy()
        copy_box(wrong, self.frames['aligned'], FIRST_DIGIT)
        with self.assertRaisesRegex(TimeoutError, '岩台六颗'):
            self.run_frames('aligned', 'aligned', *([wrong] * 55))
        self.assertEqual(self.device.events, [('jump', 'W'), 'release'])
        self.assertLess(self.device.clock, 1.5)

    def test_ridge_rejects_disconnected_or_ambiguous_templates(self):
        with self.assertRaisesRegex(ValueError, '三颗模板'):
            TrialViews({n: self.refs[n] for n in ('aligned', 'six')})
        with self.assertRaisesRegex(ValueError, '无法区分'):
            TrialViews(dict(self.refs, six=self.refs['aligned']))

    def test_unknown_screen_neither_sent_nor_saved(self):
        with self.assertRaisesRegex(ValueError, '追寻任务栏'):
            self.run_frames(np.zeros_like(self.frames['side']))
        self.assertEqual(self.device.events, [])
        self.assertFalse(list(self.root.rglob('*.png')))

    def test_conflicting_frames_invite_and_wrong_count(self):
        invite = self.frames['side'].copy()
        copy_box(invite, self.frames['invite'], INVITE)
        wrong = self.frames['side'].copy()
        copy_box(wrong, self.frames['platform'], DIGIT)
        for frames in [('side', 'fence'), (invite,), (wrong,)]:
            with self.assertRaises(ValueError):
                self.run_frames(*frames)
            self.assertEqual(self.device.events, [])

    def test_counter_change_during_motion_aborts(self):
        with self.assertRaisesRegex(ValueError, '零颗'):
            self.run_frames('side', 'side', 'platform')
        self.assertEqual(self.device.events, [('move', 'A'), 'release'])

    def test_stop_during_motion_and_redacted_diagnostics(self):
        with self.assertRaisesRegex(RuntimeError, '急停'):
            self.run_frames('side', 'side', 'side', 'fence', 'fence', RuntimeError('急停'))
        self.assertEqual(self.device.events, [('move', 'A'), 'release'])
        report = json.loads(next(self.root.rglob('run.json')).read_text('utf8'))
        self.assertTrue(report['stopped'])
        files = list(self.root.rglob('*.png'))
        self.assertEqual({path.stem for path in files}, {'start', 'motion', 'settled'})
        for path in files:
            image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(image.shape[:2], (475, 960))

    def test_one_target_frame_does_not_trigger_next_leg(self):
        with self.assertRaises(TimeoutError):
            self.run_frames('side', 'side', 'fence', *(['side'] * 50))
        self.assertEqual(self.device.events, [('move', 'A'), 'release'])

    def test_early_counter_releases_without_assuming_arrival(self):
        partial = self.frames['platform'].copy()
        copy_box(partial, self.frames['three'], DIGIT)
        with self.assertRaises(TimeoutError):
            self.run_frames('platform', 'platform', *([partial] * 60))
        self.assertLess(self.device.clock, 1.5)
        self.assertEqual(self.device.events, [('move', 'W'), 'release'])

    def test_stop_while_key_held_does_not_retry(self):
        with self.assertRaisesRegex(RuntimeError, '失焦'):
            self.run_frames('side', 'side', RuntimeError('失焦'))
        self.assertEqual(self.device.events, [('move', 'A'), 'release'])

    def test_no_motion_no_repeat(self):
        with self.assertRaises(TimeoutError):
            self.run_frames(*(['side'] * 50))
        self.assertEqual(self.device.events, [('move', 'A'), 'release'])
        self.assertLess(self.device.clock, 2.0)

    def test_invalid_calibration(self):
        with self.assertRaisesRegex(ValueError, '不完整'):
            TrialViews({'side': self.refs['side']})
        with self.assertRaisesRegex(ValueError, '缺少细节'):
            TrialViews(dict(self.refs, side=np.zeros_like(self.refs['side'])))
        with self.assertRaisesRegex(ValueError, '多个地标'):
            TrialViews(dict(self.frames, side=self.frames['fence']))

    def test_offline_calibration_roundtrip(self):
        paths = []
        for name in ('takeoff', 'net', 'invite', 'platform', 'three'):
            path = self.root / (name + '.png')
            path.write_bytes(cv2.imencode('.png', self.frames[name])[1].tobytes())
            paths.append(path)
        folder = self.root / 'refs'
        build(folder, valley=paths)
        views = TrialViews.load(folder)
        self.assertEqual(views.identify(self.frames['takeoff']), 'takeoff')
        self.assertFalse(views.refs['net'][475:].any())
        self.assertIsNone(views.identify(self.frames['aligned']))
        names = ('takeoff', 'platform', 'side', 'aligned', 'fence', 'slope', 'six', 'lamp', 'net', 'invite')
        anchors = [(i, self.frames[names[n]]) for n, i in counter_frames().items()]
        with (patch('tools.replay_valley.read_video', return_value=anchors),
              patch('tools.calibrate_trial.load_reference', side_effect=self.frames.get)):
            with self.assertRaisesRegex(ValueError, '重合'):
                add_ridge(folder, 'three', 'six', None)
            with self.assertRaisesRegex(ValueError, '3 颗'):
                add_ridge(folder, 'six', 'aligned', None)
            self.assertFalse((folder / 'valley-ridge').exists())
            add_ridge(folder, 'aligned', 'six', None)
            with self.assertRaisesRegex(ValueError, '不能覆盖'):
                add_ridge(folder, 'aligned', 'six', None)
        extended = TrialViews.load(folder)
        self.assertEqual(extended.identify(self.frames['aligned']), 'aligned')
        self.assertEqual(extended.identify(self.frames['six']), 'six')
        self.assertFalse(extended.refs['aligned'][475:].any())

    def test_gui_session_connects_once_and_honors_countdown_stop(self):
        messages = SimpleQueue()
        stop = Mock()
        with (patch('sys.platform', 'win32'), patch('core.safety.SafetyGuard') as guard,
              patch('core.input_ctrl.GameWindowLocator'), patch('core.input_ctrl.Win32BitBltCapture'),
              patch.object(TrialViews, 'load', return_value=self.views), patch('start_flow.Live') as live,
              patch('tasks.pursuit_trial.run_trial') as trial):
            guard.return_value.__enter__.return_value.is_stopped = False
            stop.wait.return_value = True
            run_pursuit_session(None, stop, messages, 'trial')
            live.assert_not_called()
            self.assertIn('已停止', messages.get_nowait())
            self.assertIsNone(messages.get_nowait())
            stop.wait.return_value = False
            run_pursuit_session(None, stop, messages, 'trial')
            live.assert_called_once()
            trial.assert_called_once_with(self.views, live.return_value, messages.put)
            trial.reset_mock()
            run_pursuit_session(None, stop, messages, 'ridge')
            trial.assert_called_once_with(self.views, live.return_value, messages.put, ridge=True)
            self.assertIsNone(messages.get_nowait())

    def test_release_error_is_fatal(self):
        device = Live.__new__(Live)
        device.executor = Mock()
        keyboard = device.executor.keyboard
        keyboard.failed_dispatch_count = 0
        keyboard.last_dispatch_error = '松键失败'
        keyboard.release_all.side_effect = lambda: setattr(keyboard, 'failed_dispatch_count', 1)
        with self.assertRaisesRegex(RuntimeError, '松键失败'):
            device.release()
