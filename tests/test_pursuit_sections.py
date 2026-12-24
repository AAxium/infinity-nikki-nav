from copy import deepcopy
from itertools import product, repeat
import json
from pathlib import Path
from queue import SimpleQueue
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from core.contracts import ConfidenceLevel, WorldCoord
from core.reference_frame import load_reference
from examples.build_pursuit_sections import build, CAPS
from start_flow import Replay, load_profile, run
from start_gui import run_pursuit_session
from tasks.pursuit import preflight
from tasks.pursuit_sections import Progress, SectionReader
from tools.calibrate_sections import add_walks, calibrate
from tasks.pursuit_navigation import GroundGuide, RouteVision
from tools.record_pursuit import analyze, build_draft, record


class Device:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.clock = 0
        self.sent = []
        self.held = False

    def frame(self):
        frame = next(self.frames)
        if isinstance(frame, Exception):
            raise frame
        self.clock += .05
        return frame

    def send(self, step):
        if self.held:
            raise AssertionError('未松键即再次发送')
        self.held = step['action'] == 'move'
        self.sent.append(step)

    def now(self):
        return self.clock

    def pause(self):
        self.clock += .01

    def release(self):
        self.held = False


class SectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name) / 'fixture'
        build(cls.root, miss_once=True)
        cls.data, cls.m = load_profile(cls.root / 'profile.json')

    def setUp(self):
        self.config = deepcopy(self.data)
        self.spec = self.config['pursuit']

    def screen(self, name, parts=(14, 15, 10), total=None):
        if total is None:
            total = sum(parts)
        a = np.zeros((540, 960, 3), np.uint8)
        for key in ['hud', name, f'count/{total}', *(f'part/{i}/{n}' for i,n in enumerate(parts,1))]:
            box, tile, _ = self.m.regions[key]
            a[box] = tile
        return a

    def check_frames(self, frames):
        self.dev = Device(frames)
        try:
            return run(self.config, self.m, self.dev, lambda _: None)
        finally:
            self.assertFalse(self.dev.held)

    def test_all_progress_combinations(self):
        checked = 0
        for state in product(*(range(n+1) for n in CAPS)):
            i = Progress(sum(state), state).next_section(CAPS)
            self.assertEqual(i, next((j for j in range(3) if state[j] != CAPS[j]), None))
            checked += 1
        self.assertEqual(checked, 2805)
        with self.assertRaises(ValueError):
            Progress(39, (14, 15, 9)).next_section(CAPS)

    def test_preflight_and_replay_from_39(self):
        self.assertFalse(preflight(self.config, self.m, '蒂多尼村')['missing_counts'])
        device = Replay(self.root / 'frames')
        self.assertEqual(run(self.config, self.m, device, lambda _: None), 'completed')
        self.assertEqual([s['direction'] for s in device.sent], ['W', 'S', 'W'])
        self.assertEqual([s['after'] for s in device.sent], [['end2'], ['start'], ['end2']])

    def test_each_missing_section_and_split_receipt(self):
        for i in range(3):
            parts = list(CAPS)
            parts[i] -= 1
            frames = ([self.screen('start', parts)]*4 + [self.screen(f'end{i+1}', CAPS)]*2
                      + [self.screen('finish', CAPS)]*2)
            self.assertEqual(self.check_frames(frames), 'completed')
            self.assertEqual(self.dev.sent[0]['after'], [f'end{i+1}'])

    def test_from_zero_rechecks_every_return(self):
        frames = [self.screen('start', (0,0,0))]*2
        p = [0,0,0]
        for i in range(3):
            frames += [self.screen('start', p)]*2
            p[i] = CAPS[i]
            if i < 2:
                frames += [self.screen(f'end{i+1}', p)]*6 + [self.screen('start', p)]*4
            else:
                frames += [self.screen('finish', p)]*2
        self.assertEqual(self.check_frames(frames), 'completed')
        self.assertEqual(len(self.dev.sent), 5)

    def test_reject_inconsistent_stale_and_wrong_start(self):
        for screen in [self.screen('start', total=38), self.screen('finish'), self.screen('start', CAPS),
                       self.screen('end2'), self.screen('invite')]:
            with self.assertRaises((ValueError, TimeoutError)):
                self.check_frames(repeat(screen, 120))
            self.assertFalse(self.dev.sent)

    def test_not_full_without_finish_and_never_follow_after_full(self):
        with self.assertRaisesRegex(TimeoutError, '完成画面'):
            self.check_frames([self.screen('start')]*4+[self.screen('end2', CAPS)]*100)
        self.assertEqual(len(self.dev.sent), 1)
        with self.assertRaisesRegex(ValueError, '冲突'):
            self.check_frames([self.screen('start')]*4+[self.screen('end2', CAPS),self.screen('finish')])

    def test_stagnation_and_rollback(self):
        start = self.screen('start')
        round_trip = [start]*2 + [self.screen('end2')]*6 + [start]*4
        with self.assertRaisesRegex(RuntimeError, '无进展'):
            self.check_frames([start]*2 + round_trip*2)
        self.assertEqual(len(self.dev.sent), 4)
        with self.assertRaisesRegex(ValueError, '倒退'):
            self.check_frames([start]*4 + [self.screen('end2',(14,14,10))]*4)

    def test_stop_motion_on_focus_loss(self):
        with self.assertRaisesRegex(RuntimeError, '失焦'):
            self.check_frames([self.screen('start')]*4+[RuntimeError('失焦')])
        self.assertEqual(len(self.dev.sent), 1)

    def test_recovery_requires_known_landing_and_rechecks_hub(self):
        section = self.spec['sections'][1]
        section['steps'][0]['timeout'] = .115
        section['recover'] = [dict(action='move', direction='A', before=['end3'], after=['start'])]
        s = self.screen('start')
        self.assertEqual(self.check_frames([s]*4+[self.screen('end3')]*4+[s]*6
                                           +[self.screen('finish',CAPS)]*2), 'completed')
        self.assertEqual([x['direction'] for x in self.dev.sent], ['W','A','W'])
        with self.assertRaises(TimeoutError):
            self.check_frames([s]*4+[self.screen('end1')]*90)
        self.assertEqual(len(self.dev.sent), 1)

    def test_invalid_unused_section_blocks_input(self):
        self.spec['sections'][-1]['back'][0]['after'] = ['missing']
        with self.assertRaises(ValueError):
            self.check_frames([])
        self.assertFalse(self.dev.sent)

    def test_partial_visible_contradiction_and_receipt_before_motion(self):
        bad = self.screen('finish', total=40)
        bad[self.m.regions['part/1/14'][0]] = 0
        with self.assertRaisesRegex(ValueError, '路段进度发生冲突'):
            self.check_frames([self.screen('start')]*4 + [bad]*2)
        with self.assertRaisesRegex(ValueError, '首次动作前'):
            self.check_frames([self.screen('start')]*2 + [self.screen('finish', CAPS)]*2)
        self.assertFalse(self.dev.sent)

    def test_loss_of_hud_or_blocked_while_holding(self):
        end = self.screen('end2')
        end[self.m.regions['hud'][0]] = 0
        for frame in [self.screen('invite'), end]:
            with self.assertRaises(ValueError):
                self.check_frames([self.screen('start')]*4 + [frame]*2)
            self.assertEqual(len(self.dev.sent), 1)

    def test_readonly_scan_and_duplicate_counts(self):
        reader = SectionReader(self.spec, self.m, scan_only=True)
        self.assertEqual(reader.scan(self.screen('start'))['next_section'], 2)
        self.assertIsNone(reader.scan(self.screen('finish', CAPS))['next_section'])
        from copy import copy
        m = copy(self.m)
        m.regions = {**self.m.regions, 'count/40': self.m.regions['count/39']}
        with self.assertRaisesRegex(ValueError, '复用'):
            preflight(self.config, m, '蒂多尼村')

    def test_replay_honors_timestamps_only_for_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(5):
                (root/f'{i}.png').write_bytes((self.root/'frames'/f'{i:04d}.png').read_bytes())
            timing = root/'timestamps.json'
            timing.write_text('[4,4.1,4.2,8,9]', 'utf8')
            with self.assertRaises(TimeoutError):
                run(self.config, self.m, Replay(root), lambda _: None)
            timing.write_text('[4,3,2,1,0]', 'utf8')
            with self.assertRaisesRegex(ValueError, '时间戳'):
                run(self.config, self.m, Replay(root), lambda _: None)

    def test_gui_rejects_simulation_before_device(self):
        q = SimpleQueue()
        with patch('start_flow.Live') as live:
            run_pursuit_session(self.root/'profile.json', Mock(), q, 'sections')
        live.assert_not_called()
        self.assertIn('实机追寻', q.get_nowait())

    def test_gui_readonly_record_has_no_device(self):
        q = SimpleQueue()
        stop = Mock()
        stop.wait.return_value = False
        with (patch('sys.platform', 'win32'), patch('core.safety.SafetyGuard') as safety,
              patch('core.input_ctrl.GameWindowLocator'), patch('core.input_ctrl.Win32BitBltCapture'),
              patch('tools.record_pursuit.record') as recorder, patch('start_flow.Live') as live):
            safety.return_value.__enter__.return_value.is_stopped = False
            run_pursuit_session(('蒂多尼村', None, 20), stop, q, 'record')
        live.assert_not_called()
        recorder.assert_called_once()
        self.assertIsNone(q.get_nowait())

    def test_navigation_validated_before_input(self):
        self.spec['sections'][2]['steps'][0] = dict(
            action='navigate', before=['start'], after=['end3'], points=[[0,0],[1,0]])
        with self.assertRaisesRegex(ValueError, 'navigation'):
            self.check_frames([])
        self.assertFalse(self.dev.sent)

    def test_navigation_and_visual_arrival_share_same_session(self):
        self.spec['navigation'] = dict(region='test', signature='abc', radius=.5, pixels_per_degree=6)
        self.spec['sections'][1]['steps'] = [dict(
            action='navigate', before=['start'], after=['end2'], points=[[0,0],[5,0]])]
        s = self.screen('start')
        with patch('tasks.pursuit_navigation.RouteVision') as factory:
            v = factory.return_value
            v.signature = 'abc'
            v.read.side_effect = [(0.,0.,0.)]*3+[(5.,0.,0.)]*2
            result = self.check_frames([s]*9+[self.screen('finish',CAPS)]*2)
        self.assertEqual(result, 'completed')
        self.assertEqual(self.dev.sent, [dict(action='move', direction='W')])


class NavigationTest(unittest.TestCase):
    def walk(self, poses):
        with patch('tasks.pursuit_navigation.RouteVision') as factory:
            v = factory.return_value
            v.signature = 'abc'
            v.read.side_effect = poses
            guide = GroundGuide(dict(region='test', signature='abc', radius=1, pixels_per_degree=6))
            self.device = Device(repeat(None, 120))
            try:
                guide.walk([[0,0],[10,0]], self.device, lambda _:None)
            finally:
                self.assertFalse(self.device.held)

    def test_steer_and_confirm(self):
        self.walk([(0,0,0)]*2+[(0,0,30),(0,0,0),(6,0,0),(10,0,0),(10,0,0)])
        self.assertTrue(0 < self.device.sent[0]['dx'] <= 72)
        self.assertEqual(self.device.sent[-1]['direction'], 'W')

    def test_reject_position_loss_drift_or_stall(self):
        for tail in [[None], [(5,9,0)], [(0,0,0)]*70]:
            with self.assertRaises((ValueError, TimeoutError)):
                self.walk([(0,0,0)]*3+tail)
            self.assertEqual(len(self.device.sent),1)
        with self.assertRaises(ValueError):
            self.walk([(2,2,0)])
        self.assertFalse(self.device.sent)

    def test_independent_base_map_and_untrusted_heading(self):
        # 使用仓库自带的已标定底图，干净检出时不依赖额外同步的区域资源。
        v = RouteVision('star_sea')
        with self.assertRaisesRegex(ValueError, '底图或坐标'):
            GroundGuide(dict(region=v.region, signature='bad'))
        with self.assertRaises(ValueError):
            RouteVision('wishfield')
        r = Mock()
        r.pose.coord = WorldCoord(v.region,0,0)
        r.pose.confidence_level = ConfidenceLevel.HIGH
        r.pose.heading_deg = 0.
        r.decision.should_halt_movement = False
        r.decision.is_pose_trusted = True
        r.heading.heading_confidence = .2
        with patch.object(v.pipeline,'process_frame',return_value=r):
            frame = np.zeros((540,960,3), np.uint8)
            self.assertIsNone(v.read(frame, 1))
            r.heading.heading_confidence = .9
            r.decision.should_halt_movement = True
            self.assertIsNone(v.read(frame, 2))
            r.decision.should_halt_movement = False
            self.assertEqual(v.read(frame, 3), (0., 0., 0.))


class RecordingTest(unittest.TestCase):
    def test_extract_ground_step_only_in_single_verified_span(self):
        spec = dict(area='蒂多尼村', landmarks={'start':'map1','end':'map2'}, sections=[{'steps':[]}])
        recording = dict(area=spec['area'], draft=True, navigation={'region':'test'}, segments=[
            dict(frames=[0,3,6], points=[[0,0],[4,0],[4,4]]),
            dict(frames=[8,10], points=[[5,5],[9,9]])])
        walk = [1,'steps','start','end',0,6]
        add_walks(spec, recording, [walk])
        self.assertEqual(len(spec['sections'][0]['steps'][0]['points']), 3)
        for last in [1,8]:
            with self.assertRaisesRegex(ValueError,'同一段'):
                add_walks(spec, recording, [[*walk[:-1],last]])

    def test_trial_vision_calibration_and_changed_background(self):
        rng = np.random.default_rng(321)
        a = rng.integers(0, 90, (540,960,3), np.uint8)
        for i, (x,y) in enumerate([(474,115), (119,190), (119,200), (119,210)]):
            cv2.putText(a, f'0/{(40,*CAPS)[i]}', (x,y), cv2.FONT_HERSHEY_SIMPLEX,
                        .38 if i == 0 else .27, (255,255,255), 1)
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp)/'sample.png'
            img.write_bytes(cv2.imencode('.png', a)[1].tobytes())
            path = Path(tmp)/'draft.json'
            missing = calibrate(path, '蒂多尼村', CAPS, [(img,0,0,0)], [('start',img,250,150,80,80)])
            self.assertIn(40, missing['count'])
            cfg, m = load_profile(path)
            self.assertTrue(cfg['draft'])
            reader = SectionReader(cfg['pursuit'], m, scan_only=True)
            changed = a.copy()
            changed[103:119,473:511] = np.maximum(a[103:119,473:511],120)
            changed[153:233,254:334] = a[150:230,250:330]
            self.assertTrue(reader.scan(changed)['at_start'])
            changed[23:85,59:126] = 0
            self.assertFalse(reader.scan(changed)['at_start'])
            changed[103:119,473:488] = 0
            with self.assertRaisesRegex(ValueError, '读数未知'):
                reader.scan(changed)

    def test_simplify_pins_cuts_and_dropouts(self):
        points = [[0,0],[1,0],[2,0],[3,0],[3,1],[3,2],None,[8,9],[9,9],[100,100],[101,100]]
        rows = [dict(seconds=i*.2,xy=xy) for i,xy in enumerate(points)]
        spans = build_draft(rows,tolerance=.1,pins=[1],cuts=[8])
        self.assertEqual([s['frames'] for s in spans],[[0,1,3,5],[7],[8],[9,10]])
        with self.assertRaises(ValueError):
            build_draft(rows, pins=[22])
        rows[3]['seconds'] = 2.
        self.assertGreater(len(build_draft(rows)),3)

    def test_record_redaction_and_no_fake_points(self):
        window = SimpleNamespace(hwnd=1,pid=2,client_rect=(0,0,960,540))
        capture, guard = Mock(), Mock()
        guard.is_stopped = False
        guard.estop_event.wait.side_effect = lambda _: setattr(guard,'is_stopped',True)
        capture.locator.locate.return_value = window
        capture.capture.return_value = SimpleNamespace(
            client_rect=window.client_rect,raw_size=(960,540),is_foreground=True,
            norm_bgr=np.ones((540,960,3),np.uint8))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/'test'
            record(folder,capture,guard,'蒂多尼村',None,1,log=lambda _:None)
            data = json.loads((folder/'draft.json').read_text(encoding='utf8'))
            self.assertTrue(data['draft'])
            self.assertEqual(data['segments'],[])
            frames = folder/'frames'
            self.assertFalse(load_reference(frames/'00000.png')[475:].any())
            analyze(frames,folder/'again.json','蒂多尼村',None)
            with self.assertRaises(FileExistsError):
                analyze(frames,folder/'again.json','蒂多尼村',None)
