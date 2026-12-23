"""心愿洞窟特殊动作只读复测。所有图案与时钟均为合成输入。"""
import unittest

import numpy as np

from tasks.pursuit_cave_hud import (
    FIRST, NORMAL, SMALL, CAT, CAT_LIT, FLOAT, AIR, CaveHUD, cannon_chain, climbing,
    icon_states, jump_events, rope_visible, spans, transitions,
)
from tools.cave_bindings import simulate_bindings, simulate_jumps, validate_bindings


class CaveHudTest(unittest.TestCase):
    def test_available_icon_is_not_open_glide(self):
        # 随机图案模拟变小前后与空中图标，只有点亮外圈才标记漂浮。
        frames = np.zeros((SMALL-FIRST+1, 73, 119), np.uint8)
        rng = np.random.default_rng(79)
        rb, mini = rng.integers(0, 255, (2, 18, 19), np.uint8)
        a, b, c, d, lit, jump = rng.integers(0, 255, (6, 21, 23), np.uint8)
        for i, icon in ((NORMAL-FIRST, rb), (SMALL-FIRST, mini), (0, rb), (1, rb), (2, mini), (3, mini), (4, mini)):
            frames[i, 37:55, 12:31] = icon
        for i, icon in ((SMALL-FIRST, a), (CAT-FIRST, b), (FLOAT-FIRST, c), (AIR-FIRST, d),
                        (NORMAL-FIRST, jump), (CAT_LIT-FIRST, lit), (0, c), (1, c), (2, a), (3, c), (4, lit)):
            frames[i, 36:57, 83:106] = icon
        y, x = np.mgrid[:73, :119]
        distance = np.hypot(x-94.7, y-46.5)
        frames[1, (distance >= 13) & (distance < 17)] = 210
        observed = icon_states(frames)
        self.assertFalse(observed['floating'][0])
        self.assertTrue(observed['floating'][1])
        self.assertTrue(observed['small'][2])
        self.assertFalse(observed['small'][3])
        self.assertTrue(observed['small'][4])
        with self.assertRaisesRegex(ValueError, '不清晰'):
            icon_states(np.zeros_like(frames))

    @staticmethod
    def takeoff():
        states = {name: np.zeros(50, bool) for name in
                  ('jump_ready', 'dim', 'normal', 'jump_arrow', 'air_icon', 'stable_air')}
        states['normal'][:] = True
        states['jump_ready'][4:10] = True
        states['dim'][10:23] = True
        states['jump_arrow'][15:20] = True
        states['air_icon'][27:30] = True
        states['stable_air'][28:30] = True
        return states

    def test_jump_needs_ordered_ground_arrow_and_air_without_flicker(self):
        states = self.takeoff()
        self.assertEqual(jump_events(states), [dict(action='jump', before=369, signal=370,
                                                    arrow=375, after=387, confirmed=389)])
        for name in ('jump_ready', 'dim', 'normal', 'jump_arrow', 'air_icon'):
            with self.subTest(missing=name):
                broken = self.takeoff()
                broken[name][:] = False
                self.assertFalse(jump_events(broken))
        states['air_icon'][29] = False
        self.assertFalse(jump_events(states))
        states['air_icon'][10:13] = True
        self.assertFalse(jump_events(states))
        self.assertFalse(jump_events({k: v[:30] for k, v in self.takeoff().items()}))

    def test_jump_taps_require_receipt_and_do_not_duplicate_movement(self):
        states = self.takeoff()
        events = jump_events(states)
        report = simulate_jumps(events, states, [dict(press_frame=365, tap=None)])
        self.assertEqual(report['taps'], [dict(action='jump', key='SPACE', press_frame=369, receipt_frame=389)])
        merged = simulate_jumps(events, states, [dict(press_frame=371, tap='SPACE')])
        self.assertFalse(merged['taps'])
        self.assertIn('前跳', merged['skipped'][0]['reason'])
        states['stable_air'][29] = False
        self.assertFalse(simulate_jumps(events, states, [])['taps'])
        with self.assertRaises(ValueError):
            validate_bindings(dict(simulation=True, keys={'jump': 'E'}))

    def test_no_repeat_without_prior_state_and_no_crossing_gaps(self):
        states = {name: np.zeros(120, bool) for name in ('normal', 'small', 'airborne', 'floating')}
        states['normal'][:10] = states['small'][11:50] = True
        states['normal'][95:120] = True
        states['floating'][10:20] = states['floating'][97:115] = True
        states['airborne'][85:96] = True
        changes, opened = transitions(states)
        self.assertEqual([e['action'] for e in changes], ['shrink', 'glide'])
        self.assertEqual(len(opened), 2)
        self.assertFalse(spans([True]*5))
        with self.assertRaisesRegex(ValueError, '缺帧'):
            CaveHUD().read(FIRST+1, None)

    def test_climb_requires_vertical_rope_small_and_sustained_displacement(self):
        roi = np.zeros((268, 210, 3), np.uint8)
        roi[:, 85:104] = (30, 160, 205)
        self.assertTrue(rope_visible(roi))
        self.assertFalse(rope_visible(roi[:, ::-1].transpose(1, 0, 2)))
        small = np.zeros(1500, bool)
        motion = {i: 6 for i in range(1650, 1662, 3)}
        self.assertFalse(climbing(motion, small))
        small[:] = True
        self.assertEqual(climbing(motion, small), [dict(rope=1, start=1647, end=1659)])
        self.assertFalse(climbing({i: 3.1 for i in motion}, small))
        del motion[1653]
        self.assertFalse(climbing(motion, small))

    @staticmethod
    def chain():
        prompt = np.zeros(271, bool)
        fire = np.zeros_like(prompt)
        small = np.zeros(7000, bool)
        prompt[84:95] = fire[105:192] = small[6921-FIRST:6934-FIRST] = True
        changes = [dict(action='shrink', before=6910, after=6921, confirmed=6926)]
        return prompt, fire, small, changes, {30: 6728, 34: 7067}

    def test_cannon_requires_ordered_shrink_prompt_fire_and_arrival(self):
        prompt, fire, small, changes, counts = self.chain()
        evidence = cannon_chain(prompt, fire, small, changes, counts)
        self.assertEqual([e['action'] for e in evidence], ['investigate', 'fire'])
        overlap = [dict(action='shrink', before=6910, after=6925, confirmed=6930)]
        self.assertEqual(cannon_chain(prompt, fire, small, overlap, counts), evidence)
        self.assertFalse(cannon_chain(prompt, fire, small, [], counts))
        self.assertFalse(cannon_chain(prompt, fire, small, changes, {30: 6728, 34: 7020}))
        self.assertFalse(cannon_chain(prompt, np.roll(fire, -55), small, changes, counts))
        self.assertFalse(cannon_chain(prompt, fire, ~small, changes, counts))
        self.assertFalse(cannon_chain(np.zeros_like(prompt), fire, small, changes, counts))

    def test_unbound_keys_do_not_guess_and_turn_is_limited(self):
        for bad in ({}, {'simulation': False, 'keys': {}}, {'simulation': True, 'keys': {'fire': 'W'}},
                    {'simulation': True, 'keys': {}, 'pixels_per_degree': float('inf')}):
            with self.assertRaises(ValueError):
                validate_bindings(bad)
        prompt, fire, small, changes, counts = self.chain()
        special = dict(changes=changes, cannon=cannon_chain(prompt, fire, small, changes, counts))
        states = dict(small=small, normal=~small, prompt=np.zeros_like(small), fire=np.zeros_like(small))
        for name, bits in [('prompt', prompt), ('fire', fire)]:
            states[name][6840-FIRST:6840-FIRST+len(bits)] = bits
        spec = dict(simulation=True, keys={'investigate': 'F', 'fire': 'E'}, pixels_per_degree=3)
        report = simulate_bindings(spec, special, states, [dict(degrees=-42)], {7066, 7067})
        self.assertEqual([e['key'] for e in report['taps']], ['F', 'E'])
        self.assertEqual(report['turn_probes'][0]['initial_dx'], -72)
        self.assertEqual(report['skipped'][0]['action'], 'shrink')
        missing = simulate_bindings(spec, special, states, [], {7067})
        self.assertEqual([e['key'] for e in missing['taps']], ['F'])
