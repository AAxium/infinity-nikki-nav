import unittest

import numpy as np

from tasks.pursuit_replay import CounterReader
from tools.replay_valley import Evidence, FIRST, GATES, Playback, Sample, verify


class ValleyReplayTest(unittest.TestCase):
    def setUp(self):
        self.refs = {}
        self.samples = []
        previous = 0
        for (_, (count, index)), vector in zip(GATES.items(), np.eye(len(GATES)), strict=True):
            if index is not None:
                self.refs[index] = (vector, vector)
            for n in [*range(previous + 1, count), *([count] * 6)]:
                self.samples.append(Sample(FIRST + len(self.samples), n, vector, vector))
            previous = count

    def test_replay_covers_every_count_without_guessing_turn_inputs(self):
        result = verify(self.samples, self.refs)
        self.assertTrue(result['simulation'])
        self.assertEqual([r['count'] for r in result['readings']], list(range(10)))
        self.assertEqual([r['target'] for r in result['gates']], list(GATES)[1:])
        turns = [g['target'] for g in result['gates'] if g['camera_unverified']]
        self.assertEqual(turns, ['左转对准岩台', '沿星光左转'])
        waits = [g['target'] for g in result['gates'] if g['action'] == 'wait']
        self.assertEqual(waits, ['高台', *turns])
        self.assertEqual([a['target'] for a in result['proposed_inputs']],
                         ['矮平石', '织梦网前', '三颗', '灰石', '六颗', '蓝花前', '九颗'])

    def test_bounce_still_needs_the_platform_before_collecting(self):
        other = self.samples[0].scene
        for sample in self.samples:
            if np.array_equal(sample.scene, self.refs[GATES['高台'][1]][0]):
                sample.scene = other
        with self.assertRaises((ValueError, TimeoutError)):
            verify(self.samples, self.refs)

    def test_scene_and_map_must_match_on_a_different_frame(self):
        check = Evidence(self.refs)
        first, other = self.samples[0], self.samples[-1]
        self.assertTrue(check.matches(first, '起点'))
        for sample in (Sample(GATES['起点'][1], 0, first.scene, first.minimap),
                       Sample(FIRST, 0, other.scene, first.minimap),
                       Sample(FIRST, 0, first.scene, other.minimap),
                       Sample(FIRST, None, first.scene, first.minimap)):
            self.assertFalse(check.matches(sample, '起点'))

    def test_replay_rejects_missing_frames_and_truncated_goal(self):
        for samples in (self.samples[1:], self.samples[:4] + self.samples[5:],
                        [s for s in self.samples if s.count != 9]):
            with self.assertRaisesRegex(ValueError, '缺帧'):
                verify(samples, self.refs)

    def test_skipped_and_reverse_counts_are_fatal(self):
        for counts in ([1], [0, None, 2], [0, 1, 0]):
            playback = Playback(Sample(i, n, np.ones(1), np.ones(1))
                                for i, n in enumerate(counts, FIRST))
            with self.assertRaisesRegex(ValueError, '倒退或跳过'):
                for _ in counts:
                    playback.frame()

    def test_calibration_does_not_prime_the_two_frame_reader(self):
        a, b = np.random.default_rng(43).integers(0, 256, (2, 45, 80, 3), dtype=np.uint8)
        reader = CounterReader({3: a, 6: b})
        self.assertEqual(reader.classify(a), 3)
        self.assertIsNone(reader.read(a))
        self.assertEqual(reader.classify(b), 6)
        self.assertEqual(reader.read(a), 3)
        self.assertIsNone(reader.read(np.zeros_like(a)))
        self.assertIsNone(reader.read(a))
