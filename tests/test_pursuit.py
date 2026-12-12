import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from examples.build_flows import make
from start_flow import Replay, load_profile, run
from tasks.pursuit import pursue


class PursuitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name) / 'pursuit'
        make(cls.root, pursuit=True)

    def setUp(self):
        self.config, self.markers = load_profile(self.root / 'profile.json')
        self.spec = self.config['pursuit']
        self.device = Replay(self.root / 'frames')
        self.device.release = Mock()

    def prepare(self):
        return pursue(self.config, self.markers, self.device, Mock(), prepare_only=True)

    def test_fourth_page_before_start(self):
        run(self.config, self.markers, self.device, Mock())
        self.assertEqual(
            [s['action'] for s in self.device.sent], ['hold', 'key', 'key', 'key', 'click', 'move']
        )

    def test_other_slot_and_prepare_only(self):
        frames = [self.device.frame() for _ in range(14)]
        a, b = (self.markers.regions[k][0] for k in ('Claw', 'Slot2'))
        for frame in frames[10:12]:
            frame[b] = frame[a]
            frame[a] = 0
        self.device.frame = Mock(side_effect=frames)
        self.assertEqual(self.prepare(), ('蜗牛农场', ('黏黏爪', '漂浮')))
        self.assertEqual(self.device.sent[-1]['point'], self.markers.regions['Slot2'][2])

    def test_missing(self):
        self.spec['icons']['黏黏爪'] = 'Slot2'
        with self.assertRaisesRegex(ValueError, '均未找到'):
            self.prepare()
        self.assertEqual(len(self.device.sent), 4)
        self.device.release.assert_called()

    def test_already_equipped(self):
        self.spec['equipped']['黏黏爪'] = 'Card'
        self.prepare()
        self.assertFalse(self.device.sent)

    def test_no_outfit(self):
        self.spec['cards']['Card'] = '蒂多尼村'
        self.assertEqual(self.prepare()[1], ())
        self.assertFalse(self.device.sent)

    def test_unknown(self):
        self.spec['cards']['Card'] = '未知'
        with self.assertRaisesRegex(ValueError, '未知'):
            self.prepare()
        self.assertFalse(self.device.sent)

    def test_unconfirmed(self):
        self.spec['equipped']['黏黏爪'] = 'Slot2'
        with self.assertRaisesRegex(ValueError, '回放帧不足'):
            run(self.config, self.markers, self.device, Mock())
        self.assertEqual(self.device.sent[-1]['action'], 'click')
        self.device.release.assert_called()

    def test_conflict(self):
        self.spec['cards']['Card2'] = '花田民居'
        self.markers.regions['Card2'] = self.markers.regions['Card']
        with self.assertRaisesRegex(ValueError, '不唯一'):
            self.prepare()
        self.assertFalse(self.device.sent)

    def test_invalid_path_before_input(self):
        self.spec['steps']['蜗牛农场'][0]['after'] = ['Missing']
        with self.assertRaisesRegex(ValueError, '标记'):
            run(self.config, self.markers, self.device, Mock())
        self.assertFalse(self.device.sent)

    def test_duplicate_slots_refuse_click(self):
        self.spec['slots'].append('Claw')
        with self.assertRaisesRegex(ValueError, '多个槽位'):
            self.prepare()
        self.assertNotIn('click', [s['action'] for s in self.device.sent])

    def test_card_closed_before_wheel(self):
        self.spec['enter'] = {'蜗牛农场': [
            {'action': 'key', 'key': 'ESC', 'before': ['Card'], 'after': ['Start']}
        ]}
        self.spec['ready'] = 'Start'
        frames = list(self.device.frames)
        self.device.frames = iter(frames[:4] + frames[14:16] * 2 + frames[4:])
        self.prepare()
        self.assertEqual(self.device.sent[0]['key'], 'ESC')
        self.assertEqual(self.device.sent[-1]['action'], 'click')
