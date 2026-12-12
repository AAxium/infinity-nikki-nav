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
            self.assertGreaterEqual(len(route['segments']), 2)
            self.assertTrue(all(0 <= s['second'] < route['duration'] for s in route['segments']))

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
