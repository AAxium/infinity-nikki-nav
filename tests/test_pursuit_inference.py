from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from tasks.pursuit_inference import ActionReader, background_shift, events, map_motion
from tasks.pursuit_sections import SectionReader
from tasks.visual_flow import compile_steps, load_profile
from tools.calibrate_sections import add_video_steps, calibrate
from tools.infer_pursuit import analyze


class InferenceTest(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(19)
        self.jump = rng.integers(0, 256, (27, 24), dtype=np.uint8)
        self.flower = rng.integers(0, 256, (29, 27), dtype=np.uint8)
        self.reader = ActionReader(self.jump, self.flower)
        self.screen = np.zeros((480, 852, 3), np.uint8)
        self.screen[:] = (90, 45, 40)

    def test_flower_does_not_count_gold_ready_ring(self):
        f = self.screen
        f[422:451, 31:58] = self.flower[..., None]
        self.assertTrue(self.reader.read(0, f)['glide'])
        cv2.circle(f, (44, 438), 25, (60, 190, 255), 5)
        self.assertFalse(self.reader.read(.1, f)['glide'])
        f[:] = (90, 45, 40)
        f[422:451, 31:58] = (self.flower//2)[..., None]
        self.assertFalse(self.reader.read(.2, f)['glide'])

    def test_jump_flash_needs_recent_icon_at_same_location(self):
        f = self.screen
        f[433:460, 742:766] = self.jump[..., None]
        original = f.copy()
        self.assertFalse(self.reader.read(0, f)['jump'])
        f[433:460, 742:766] = (60, 140, 235)
        self.assertTrue(self.reader.read(.1, f)['jump'])
        self.assertFalse(self.reader.read(.2, f)['jump'])
        self.reader.read(.3, original)
        self.assertFalse(self.reader.read(.9, f)['jump'])

    def test_motion_cannot_use_character_or_flat_frame(self):
        prev = np.zeros((240, 426), np.uint8)
        center = prev.copy()
        center[65:174, 180:239] = 255
        self.assertIsNone(background_shift(prev, center))
        rng = np.random.default_rng(7)
        a = cv2.GaussianBlur(rng.integers(0, 255, prev.shape, np.uint8), (5, 5), 1)
        x, y = background_shift(a, np.roll(a, 11, axis=0))
        self.assertAlmostEqual(x, 0, delta=1)
        self.assertAlmostEqual(y, 11, delta=1)

    def test_discontinuity_and_uplift_are_not_jumps(self):
        rows = [dict(t=t, rise=True, glide=False, jump=False) for t in (0, .1, .4, .5, .6)]
        self.assertEqual(events(rows), [dict(kind='rise', start=.4, end=.6, samples=3)])

    def test_turn_sign_and_ignoring_stalls(self):
        legs = map_motion([50, 0, 0, 0, -3, 4, -3, 4, -3, 4, 0], 5, range(5))
        self.assertEqual(legs[0]['start'], 10)
        self.assertEqual(legs[1]['turn_degrees'], 90)
        self.assertNotIn('turn_degrees', legs[2])

    def test_partial_video_and_wrong_resolution(self):
        with patch('tools.infer_pursuit.frames', return_value=[(10., self.screen)]):
            with self.assertRaisesRegex(ValueError, '未覆盖'):
                analyze('落石谷', Path('clip.mp4'), self.reader)
        with self.assertRaisesRegex(ValueError, '852'):
            self.reader.read(0, self.screen[:240])


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.evidence = dict(draft=True, area='落石谷', source='BV1mBDYBAELq_p6.mp4', events=[
            dict(id=1, start=8.3, kind='rise', key='F', action='click'),
            dict(id=2, start=20.1, kind='glide'),
        ])
        self.spec = dict(area='落石谷', landmarks=['start', 'rock', 'end'], equipped={},
                         sections=[dict(steps=[], back=[])])
        self.jump = (1, 'steps', 'start', 'rock', 1, 'jump', 'W')
        self.glide = (1, 'steps', 'rock', 'end', 2, 'glide', '-')

    def test_explicit_link_uses_only_whitelisted_fields_and_checks_ability(self):
        add_video_steps(self.spec, self.evidence, [self.jump, self.glide])
        jump, glide = self.spec['sections'][0]['steps']
        self.assertEqual(jump['action'], 'jump')
        self.assertNotIn('key', jump)
        self.assertEqual(glide['ability'], '飞花滑翔')
        self.assertIn(self.spec['equipped']['飞花滑翔'], glide['before'])
        self.assertNotIn('direction', glide)

    def test_mismatched_area_invalid_action_and_order(self):
        for evidence, links in [
                (dict(self.evidence, area='蒂多尼村'), [self.jump]),
                (self.evidence, [(*self.jump[:5], 'click', 'W')]),
                (self.evidence, [(*self.jump[:5], 'glide', 'W')]),
                (self.evidence, [(*self.jump[:6], 'F')]),
                (self.evidence, [self.jump, self.jump]),
                (self.evidence, [self.jump, (1, 'steps', 'rock', 'end', 1, 'jump', 'W')])]:
            with self.assertRaises(ValueError):
                add_video_steps(deepcopy(self.spec), evidence, links)

    def test_confirmed_passive_motion_cutaways_and_hud_flashes_are_not_inputs(self):
        for area, part, start, end, kind in [
                ('落石谷', 6, 10.3, 10.6, 'rise'), ('落石谷', 6, 85.8, 86, 'rise'),
                ('落石谷', 6, 16, 16.2, 'rise'), ('落石谷', 6, 17.7, 17.9, 'rise'),
                ('布灵村', 9, 135, 135.1, 'rise'), ('布灵村', 9, 141.2, 141.4, 'rise'),
                ('迷雾森林', 12, 125.3, 125.3, 'jump'), ('迷雾森林', 12, 125.5, 125.5, 'jump'),
                ('迷雾森林', 12, 137.1, 137.1, 'jump'), ('蒂多尼村', 16, 27.6, 27.6, 'jump'),
                ('蒂多尼村', 16, 33.1, 33.1, 'jump')]:
            with self.subTest(area=area, t=start):
                spec = dict(deepcopy(self.spec), area=area)
                evidence = dict(draft=True, area=area, source=f'BV1mBDYBAELq_p{part}.mp4',
                                events=[dict(id=1, kind=kind, start=start, end=end)])
                with self.assertRaisesRegex(ValueError, '不能作为主动输入'):
                    add_video_steps(spec, evidence, [self.jump])
                self.assertEqual(spec['sections'][0]['steps'], [])

    def test_video_exclusions_are_source_specific_and_end_at_cut_back(self):
        spec = dict(deepcopy(self.spec), area='布灵村')
        evidence = dict(self.evidence, area=spec['area'], source='BV1mBDYBAELq_p9.mp4',
                        events=[dict(id=1, kind='rise', start=10.3),
                                dict(id=2, kind='rise', start=4352 / 30)])
        add_video_steps(spec, evidence, [self.jump, (1, 'steps', 'rock', 'end', 2, 'jump', 'W')])
        self.assertEqual(len(spec['sections'][0]['steps']), 2)

    def test_calibration_extra_zero_and_blocked_screen(self):
        rng = np.random.default_rng(19)
        f = rng.integers(0, 90, (540, 960, 3), np.uint8)
        for i, (x, y) in enumerate([(474, 115), (119, 190), (119, 200), (119, 210)]):
            cv2.putText(f, f'0/{(40, 9, 16, 15)[i]}', (x, y), 0, .38 if i == 0 else .27,
                        (255, 255, 255), 1)
        alternate = f.copy()
        alternate[103:119, 473:511] = np.minimum(alternate[103:119, 473:511], 225)
        blocked = f.copy()
        blocked[300:330, 420:475] = rng.integers(0, 255, (30, 55, 3), np.uint8)
        blocked[150:230, 400:480] = rng.integers(0, 255, (80, 80, 3), np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b, c = [root / f'{n}.png' for n in range(3)]
            for path, image in zip((a, b, c), (f, alternate, blocked)):
                path.write_bytes(cv2.imencode('.png', image)[1].tobytes())
            evidence = root / 'actions.json'
            evidence.write_text(json.dumps(self.evidence), encoding='utf8')
            cfg = root / 'profile.json'
            calibrate(cfg, '落石谷', (9, 16, 15), [(a, 0, 0, 0)],
                      [('start', a, 250, 150, 80, 80), ('rock', c, 400, 150, 80, 80)],
                      count_variants=[(b, 0)], blocked=[(c, 420, 300, 55, 30)],
                      evidence=evidence, video_steps=[self.jump])
            data, markers = load_profile(cfg)
            self.assertTrue(data['draft'])
            reader = SectionReader(data['pursuit'], markers, scan_only=True)
            self.assertEqual(reader.scan(alternate)['total'], 0)
            with self.assertRaisesRegex(ValueError, '拦截'):
                reader.scan(blocked)
            steps = compile_steps(data['pursuit']['sections'][0]['steps'], reader.markers, {})
            self.assertEqual(steps[0]['key'], 'SPACE')
