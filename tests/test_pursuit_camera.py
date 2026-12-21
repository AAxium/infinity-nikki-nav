from unittest import TestCase

import numpy as np

from tasks.pursuit_camera import RidgeControl, RidgePose, ridge_offset, view_angle
from tasks.pursuit_trial import MAP
from tools.replay_valley import measure_turns


def make_map(angle, offset=(0, 0)):
    # 镜头和固定地形分别变化，中心箭头始终不变。
    x, y = offset
    frame = np.full((100, 130, 3), (79, 150, 170), np.uint8)
    rng = np.random.default_rng(42)
    frame[24+y:45+y, 61+x:118+x] = rng.integers(40, 200, (21, 57, 3))
    frame[45+y:56+y, 98+x:116+x] = rng.integers(40, 200, (11, 18, 3))
    yy, xx = np.mgrid[-60:40, -89:41]
    delta = (np.degrees(np.arctan2(yy, xx)) - angle + 180) % 360 - 180
    frame[abs(delta) < 45] = (122, 175, 190)
    frame[56:64, 85:94] = (255, 235, 177)
    return frame


class Feedback:
    """模拟鼠标灵敏度和位移。只有收到输入才更新状态。"""

    def __init__(self, sensitivity=.25):
        self.clock = 0.
        self.events = []
        self.walking = False
        self.sensitivity = sensitivity
        self.angle = 114
        self.offset = (2, 4)
        self.move = True
        self.visible = True
        self.controls = RidgeControl(make_map(114, self.offset), make_map(65))

    def now(self):
        return self.clock

    def pause(self):
        self.clock += .04
        if self.walking and self.move:
            self.offset = {(2, 4): (2, 3), (2, 3): (1, 2), (1, 2): (0, 0)}[self.offset]

    def send(self, step):
        if self.walking:
            raise AssertionError('前进中不允许转向')
        self.events.append(step)
        if step['action'] == 'turn':
            self.angle += step['dx'] * self.sensitivity
        else:
            self.walking = True

    def release(self):
        self.walking = False

    def observe(self):
        return self.controls.read(make_map(self.angle, self.offset), self.visible and not any(self.offset))

    def run(self):
        self.controls.align(self, self.observe, lambda _: None)


class RidgeSimulator(Feedback):
    """使用提供的起止画面，中间的扇形和地图移动由测试生成。"""

    def __init__(self, scenes, start='platform', blocked=None):
        super().__init__()
        self.scenes = scenes
        self.stage = start
        self.blocked = blocked

    def frame(self):
        if self.stage != 'turn':
            return self.scenes[self.stage]
        if self.blocked is not None:
            return self.blocked
        if not any(self.offset):
            return self.scenes['aligned']
        frame = self.scenes['three'].copy()
        x, y, w, h = MAP
        region = np.s_[y:y+h, x:x+w]
        frame[region] = make_map(self.angle, self.offset)[region]
        return frame

    def send(self, step):
        if self.stage == 'platform':
            self.stage = 'three'
            self.events.append(step)
        elif step['action'] == 'jump':
            if self.walking:
                raise AssertionError('接近目标后必须先松键')
            self.stage = 'six'
            self.events.append(step)
        else:
            self.stage = 'turn'
            super().send(step)


class CameraTest(TestCase):
    def test_map_pose_separates_heading_and_translation(self):
        goal = make_map(65)
        for angle in (65, 75, 99, 114):
            frame = make_map(angle, (2, 4))
            self.assertLessEqual(abs(view_angle(frame) - angle), 2)
            self.assertEqual(ridge_offset(frame, goal), (2, 4))
        blank = np.full_like(goal, 100)
        self.assertIsNone(view_angle(blank))
        self.assertIsNone(ridge_offset(blank, goal))
        mixed = make_map(90, (2, 4))
        mixed[45:61, 98:118] = goal[45:61, 98:118]
        self.assertIsNone(ridge_offset(mixed, goal))
        with self.assertRaisesRegex(ValueError, '左转角度'):
            RidgeControl(blank, goal)

    def test_sensitivity_is_measured_each_run_before_walking(self):
        lengths = []
        for rate in (.08, .25, .60):
            with self.subTest(rate=rate):
                dev = Feedback(rate)
                dev.run()
                self.assertFalse(dev.walking)
                self.assertEqual(dev.events[-1], {'action': 'move', 'direction': 'W'})
                self.assertTrue(all(-72 <= s['dx'] < 0 for s in dev.events[:-1]))
                self.assertLessEqual(abs(dev.angle - 65), 6)
                self.assertEqual(dev.offset, (0, 0))
                lengths.append(len(dev.events))
        self.assertGreater(lengths[0], lengths[-1])

    def test_inverted_or_unresponsive_mouse_cannot_start_movement(self):
        for rate in (0, -.3, 2.0):
            dev = Feedback(rate)
            with self.assertRaises((ValueError, TimeoutError)):
                dev.run()
            self.assertEqual(dev.events, [{'action': 'turn', 'dx': -32}])

    def test_motion_failure_releases_and_does_not_retry(self):
        for problem in ('move', 'visible'):
            dev = Feedback()
            setattr(dev, problem, False)
            with self.assertRaisesRegex((TimeoutError, ValueError), '未接近|取消起跳'):
                dev.run()
            self.assertFalse(dev.walking)
            self.assertEqual(sum(s['action'] == 'move' for s in dev.events), 1)

    def test_offset_or_loss_during_motion_stops(self):
        for hazard in ('drift', 'stop'):
            dev = Feedback()
            read = dev.observe

            def observe():
                if dev.walking:
                    if hazard == 'stop':
                        raise RuntimeError('急停')
                    return RidgePose(65, (5, 1), False)
                return read()

            dev.observe = observe
            with self.assertRaisesRegex((RuntimeError, ValueError), '偏离|急停'):
                dev.run()
            self.assertFalse(dev.walking)
            self.assertEqual(dev.events[-1]['action'], 'move')

    def test_guide_requires_measurable_left_turn_even_across_wrap(self):
        gates = [{'frame': 0}, {'frame': 9, 'target': '岩台', 'camera_unverified': True}]
        readings = [-175, 178, 167, 155, None, 134, 120, 118, 115, 115]
        turn, = measure_turns(gates, readings)
        self.assertEqual(turn['left_degrees'], 70)
        self.assertEqual(turn['samples'], 9)
        for invalid in [[None] * 10, [45] * 10, readings[::-1]]:
            with self.assertRaisesRegex(ValueError, '扇形|不一致'):
                measure_turns(gates, invalid)
