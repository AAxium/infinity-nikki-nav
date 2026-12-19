import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import numpy as np

from core.mapping.region import resolve_region_dir
from core.task.collector import CollectionInteractor
from core.vision.collectible_detector import CollectibleDetector
from examples.build_flows import make
from start_flow import Replay, load_profile, main, run
from tasks.pursuit import KNOWLEDGE, _stable
from tasks.route_graph import RouteGraph
from tasks.visual_flow import compile_steps, execute
from tools.sync_pursuit import render


def graph_spec():
    return {
        'goal': 'roof',
        'max_jump': 3,
        'nodes': {
            'ground': {'marker': 'Start', 'xyz': [0, 0, 0], 'floor': 0},
            'ledge': {'marker': 'Ledge', 'xyz': [3, 0, 1], 'floor': 1},
            'roof': {'marker': 'Landed', 'xyz': [0, 0, 2], 'floor': 2},
        },
        'edges': [
            {
                'from': 'ground',
                'to': 'roof',
                'kind': 'jump',
                'steps': [{'action': 'jump', 'before': ['Start'], 'after': ['Landed'], 'timeout': 0.1}],
            },
            {
                'from': 'ground',
                'to': 'ledge',
                'kind': 'stairs',
                'steps': [{'action': 'move', 'direction': 'W', 'before': ['Start'], 'after': ['Ledge']}],
            },
            {
                'from': 'ledge',
                'to': 'roof',
                'kind': 'lift',
                'steps': [{'action': 'wait', 'before': ['Ledge'], 'after': ['Landed']}],
            },
        ],
    }


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name)
        make(cls.base / 'route')
        make(cls.base / 'daily', daily=True)

    def setUp(self):
        self.cfg, self.markers = load_profile(self.base / 'route/profile.json')
        self.device = Replay(self.base / 'route/frames')
        self.graph = RouteGraph(graph_spec(), self.markers, {})

    def test_dark_and_near_never_prove_collection(self):
        detector = CollectibleDetector.from_profiles_json(Path('configs/collectible_profiles.json'))
        guard = Mock()
        guard.enforce_guard.return_value = True, 'ok'
        resources = Mock()
        obj = CollectionInteractor(detector, guard, resources)
        for i in range(4):
            result = obj.step(
                'x', 'starlight_pursuit', np.full((540, 960, 3), i * 30, np.uint8), distance_to_target=0
            )
            self.assertEqual(result.actual_yield, 0)
        resources.mark_collected.assert_not_called()

    def test_map_alias(self):
        with self.assertRaisesRegex(ValueError, '重复'):
            resolve_region_dir('wishfield', Path('maps'))
        self.assertTrue(resolve_region_dir('star_sea', Path('maps')).is_dir())

    def test_knowledge_and_html_consistent(self):
        html = Path('routes/starlight_pursuit.html').read_text(encoding='utf8')
        self.assertEqual(render(html, KNOWLEDGE), html)
        self.assertEqual(len(KNOWLEDGE['routes']), 17)
        for route in KNOWLEDGE['routes'].values():
            segments = route['segments']
            self.assertGreaterEqual(len(segments), 3)
            seconds = [s['second'] for s in segments]
            self.assertEqual(seconds, sorted(set(seconds)))
            for s in segments:
                self.assertTrue(s['landmark'].strip() and s['note'].strip())
                self.assertRegex(s.get('url', route['url']), r'^https://www\.bilibili\.com/video/BV\w+/\?p=\d+$')
            self.assertTrue(all(0 <= s['second'] < route['duration'] for s in route['segments']))

    def test_pursuit_video_coverage(self):
        for part, (name, route) in enumerate(KNOWLEDGE['routes'].items(), 1):
            with self.subTest(name=name):
                replay = route['replay']
                self.assertEqual(replay['url'], f'https://www.bilibili.com/video/BV1mBDYBAELq/?p={part}')
                count, previous = 0, replay['start']
                for group in replay['groups']:
                    self.assertEqual(group['first'], count + 1)
                    self.assertLessEqual(group['first'], group['last'])
                    self.assertTrue(previous <= group['near'] <= group['observed'] < route['duration'])
                    self.assertTrue(group['scene'].strip())
                    count, previous = group['last'], group['observed']
                self.assertEqual(count, 38 if name == '乐佳朵街区' else 40)
                self.assertTrue(replay['tracks'])
                end = -1
                for track in replay['tracks']:
                    self.assertEqual(len(track) % 2, 1)
                    self.assertEqual(track[1:3], [0, 0])
                    self.assertGreater(track[0], end)
                    end = track[0] + len(track) // 2 - 1
                    self.assertLessEqual(end, previous * replay['hz'])

    def test_comparison_uses_separate_timeline(self):
        for part, area in enumerate(('纪念山地', '花焰群岛遗迹区', '花田民居'), 1):
            replay = KNOWLEDGE['routes'][area]['replay']
            alt = replay['comparison']
            self.assertEqual(alt['url'], f'https://www.bilibili.com/video/BV1EA4kzvE3A/?p={part}')
            self.assertEqual([p['count'] for p in alt['checkpoints']],
                             [0] + [g['last'] for g in replay['groups']])
            times = [p['video_s'] for p in alt['checkpoints']]
            self.assertEqual(times, sorted(set(times)))
            self.assertGreater(times[0], 0)

    def test_counter_frames_stay_inside_reviewed_intervals(self):
        for name, route in KNOWLEDGE['routes'].items():
            with self.subTest(name=name):
                replay = route['replay']
                fps = replay['fps']
                self.assertEqual(fps, 30)
                samples = replay['counter_frames']
                self.assertTrue(samples)
                bounds = {}
                start = round(replay['start'] * fps)
                for group in replay['groups']:
                    end = round(group['observed'] * fps)
                    for count in range(group['first'], group['last']):
                        bounds[count] = (start, end)
                    start = end
                last_count = last_frame = 0
                for sample in samples:
                    count, frame = sample['count'], sample['frame']
                    self.assertIs(type(frame), int)
                    self.assertGreater(count, last_count)
                    self.assertGreater(frame, last_frame)
                    low, high = bounds[count]
                    self.assertTrue(low < frame < high)
                    if name == '布灵村':
                        self.assertFalse(134.6 <= frame / fps < 145.2)
                    last_count, last_frame = count, frame

    def test_directed_jump(self):
        self.assertEqual(self.graph.path('ground'), (('ground', 0),))
        self.assertEqual(self.graph.path('ledge'), (('ledge', 0),))
        self.assertEqual(len(self.graph.path('ground', {('ground', 0)})), 2)
        spec = graph_spec()
        spec['goal'] = 'ground'
        with self.assertRaises(ValueError):
            RouteGraph(spec, self.markers, {}).path('roof')

    def test_no_impossible_crossing(self):
        for kind in ['walk', 'drop', 'jump']:
            spec = graph_spec()
            spec['max_jump'] = 1
            spec['edges'][0]['kind'] = kind
            with self.assertRaises(ValueError):
                RouteGraph(spec, self.markers, {})

    def test_counted_graph_avoids_shortcut_and_checks_arrival(self):
        spec = graph_spec()
        spec['start'] = 'ground'
        spec['nodes']['ledge']['checkpoint'] = 4
        spec['nodes']['roof']['checkpoint'] = 8
        graph = RouteGraph(spec, self.markers, {})
        frames = list(self.device.frames)
        self.device.frames = iter([frames[0]] * 4 + [frames[2]] * 6 + [frames[14]] * 4)
        counts = []
        graph.travel(self.markers, self.device, Mock(), _stable, verify=counts.append)
        self.assertEqual(counts, [4, 8])
        self.assertEqual([x['action'] for x in self.device.sent], ['move'])

    def test_counted_graph_missed_pickup_is_not_a_navigation_timeout(self):
        spec = graph_spec()
        spec['start'] = 'ground'
        spec['nodes']['ledge']['checkpoint'] = 4
        graph = RouteGraph(spec, self.markers, {})
        frames = list(self.device.frames)
        self.device.frames = iter([frames[0]] * 4 + [frames[2]] * 4)
        verify = Mock(side_effect=TimeoutError('漏拾'))
        with self.assertRaisesRegex(TimeoutError, '漏拾'):
            graph.travel(self.markers, self.device, Mock(), _stable, verify=verify)
        verify.assert_called_once_with(4)
        self.assertEqual(len(self.device.sent), 1)

    def test_unreachable_required_checkpoint_rejected_before_navigation(self):
        spec = graph_spec()
        spec['start'] = 'ground'
        spec['nodes']['ledge']['checkpoint'] = 4
        del spec['edges'][1]
        with self.assertRaisesRegex(ValueError, '没有可达'):
            RouteGraph(spec, self.markers, {})

    def test_stuck_relocate_and_detour(self):
        frames = list(self.device.frames)
        self.device.frames = iter([frames[0]] * 12 + [frames[2]] * 6 + [frames[14]] * 4)
        self.graph.travel(self.markers, self.device, Mock(), _stable)
        self.assertEqual([s['action'] for s in self.device.sent], ['jump', 'move'])

    def test_resume_on_ledge(self):
        frames = list(self.device.frames)
        self.device.frames = iter([frames[2]] * 4 + [frames[14]] * 4)
        self.graph.travel(self.markers, self.device, Mock(), _stable)
        self.assertFalse(self.device.sent)

    def test_stop_on_refill_popup(self):
        cfg, m = load_profile(self.base / 'daily/profile.json')
        dev = Replay(self.base / 'daily/frames')
        m.regions['refill'] = m.regions['confirm']
        with self.assertRaisesRegex(ValueError, '禁止操作'):
            run(cfg, m, dev, Mock())
        self.assertFalse(dev.sent)

    def test_no_exchange_without_materials(self):
        cfg, m = load_profile(self.base / 'daily/profile.json')
        dev = Replay(self.base / 'daily/frames')
        m.regions['stock/ready'] = m.regions['stock/low']
        with self.assertRaises(ValueError):
            run(cfg, m, dev, Mock())
        self.assertEqual(sum(s['action'] == 'click' for s in dev.sent), 1)

    def test_form_needs_evidence(self):
        raw = dict(self.cfg['route'][-1], form=['Small', 'Small'])
        with self.assertRaisesRegex(ValueError, '形态'):
            compile_steps([raw], self.markers, self.cfg['bindings'])

    def test_mid_route_equipment_dispatch(self):
        switch = Mock()
        raw = {'action': 'equip', 'ability': '漂浮', 'before': ['Start'], 'after': ['Ledge']}
        execute(
            compile_steps([raw], self.markers, {}, equipment={'漂浮': switch}),
            self.markers,
            self.device,
            Mock(),
        )
        switch.assert_called_once()

    def test_replay_log(self):
        path = self.base / 'report.json'
        self.assertEqual(
            main(
                [
                    str(self.base / 'route/profile.json'),
                    '--replay',
                    str(self.base / 'route/frames'),
                    '--report',
                    str(path),
                ]
            ),
            0,
        )
        result = json.loads(path.read_text(encoding='utf8'))
        self.assertTrue(result['passed'])
        self.assertEqual(len(result['inputs']), 4)

    def test_valley_without_pickup_fails(self):
        root = self.base / 'valley'
        make(root, valley=True)
        cfg, m = load_profile(root / 'profile.json')
        dev = Replay(root / 'frames')
        run(cfg, m, dev, Mock())
        self.assertEqual([s['action'] for s in dev.sent], ['key', 'click', 'jump', 'glide'])
        dev = Replay(root / 'frames')
        paths = list(dev.frames)
        dev.frames = iter(paths[:-2] + [paths[-3]] * 65)
        with self.assertRaisesRegex(TimeoutError, '拾取'):
            run(cfg, m, dev, Mock())

    def test_stock_limit(self):
        from tasks.daily_plan import plan_daily

        data = json.loads(Path('examples/daily_wishes.json').read_text(encoding='utf8'))
        best = plan_daily(dict(data, stock_units=1))['best']
        self.assertEqual((best['exchange_units'], best['leftover_energy']), (1, 37))
        data['wishes'][2]['energy'] = 65
        self.assertEqual(plan_daily(dict(data, stock_units=0))['best']['energy_credit'], [])

    def test_local_video_roundtrip(self):
        import cv2

        from tools.replay_video import extract

        path = self.base / 'video.avi'
        out = self.base / 'video-frames'
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 40, (320, 180))
        self.assertTrue(writer.isOpened())
        for i in range(20):
            writer.write(np.full((180, 320, 3), i * 10, np.uint8))
        writer.release()
        self.assertEqual(extract(path, out, 0, 0.5), 10)
        self.assertEqual(Replay(out).frame().shape, (540, 960, 3))
        with self.assertRaises(FileExistsError):
            extract(path, out, 0, 0.5)

    def test_scene_change_is_not_a_pickup(self):
        import cv2

        detector = CollectibleDetector.from_profiles_json(Path('configs/collectible_profiles.json'))
        executor = Mock()
        executor.enforce_guard.return_value = True, 'ok'
        resources = Mock()
        obj = CollectionInteractor(detector, executor, resources)
        orb = np.full((540, 960, 3), (75, 100, 80), np.uint8)
        cv2.circle(orb, (480, 300), 14, (220, 240, 255), -1)
        for frame in [orb, orb, np.full_like(orb, 160)]:
            r = obj.step('x', 'starlight_pursuit', frame, distance_to_target=1)
            self.assertEqual(r.actual_yield, 0)
        resources.mark_collected.assert_not_called()
