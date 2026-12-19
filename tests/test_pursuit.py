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
        frames = [self.device.frame() for _ in range(30)]
        a, b = (self.markers.regions[k][0] for k in ('Claw', 'Slot2'))
        for frame in frames[22:28]:
            frame[b] = frame[a]
            frame[a] = 0
        self.device.frame = Mock(side_effect=frames)
        self.device.now = lambda: self.device.frame.call_count / 20
        self.assertEqual(self.prepare(), ('蜗牛农场', ('黏黏爪', '漂浮')))
        self.assertEqual(self.device.sent[-1]['point'], self.markers.regions['Slot2'][2])

    def test_missing(self):
        self.spec['icons']['黏黏爪'] = 'Slot2'
        with self.assertRaisesRegex(ValueError, '均未找到'):
            self.prepare()
        self.assertEqual(len(self.device.sent), 4)
        self.device.release.assert_called()

    def test_already_equipped(self):
        frames = [self.device.frame() for _ in range(4)]
        region, patch, _ = self.markers.regions['Equipped']
        for frame in frames:
            frame[region] = patch
        self.device.frame = Mock(side_effect=frames)
        self.prepare()
        self.assertFalse(self.device.sent)

    def test_custom_look_alternate_active_marker_skips_wheel(self):
        frames = [self.device.frame() for _ in range(4)]
        self.spec['equipped']['黏黏爪'] = ['Slot2', 'Equipped']
        for frame in frames:
            region, patch, _ = self.markers.regions['Equipped']
            frame[region] = patch
            h, w = frame.shape[:2]
            frame[h//2:3*h//4, w//3:2*w//3] = (55, 130, 245)
        self.device.frame = Mock(side_effect=frames)
        self.prepare()
        self.assertFalse(self.device.sent)

    def test_conflicting_active_abilities_stop_before_input(self):
        frames = [self.device.frame() for _ in range(4)]
        self.spec['equipped']['漂浮'] = 'Slot2'
        for frame in frames:
            for name in ('Slot2', 'Equipped'):
                region, patch, _ = self.markers.regions[name]
                frame[region] = patch
        self.device.frame = Mock(side_effect=frames)
        with self.assertRaisesRegex(ValueError, '当前能力识别冲突'):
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
        self.spec['enter'] = {
            '蜗牛农场': [{'action': 'key', 'key': 'ESC', 'before': ['Card'], 'after': ['Start']}]
        }
        self.spec['ready'] = 'Start'
        frames = list(self.device.frames)
        self.device.frames = iter(frames[:4] + frames[32:34] * 2 + frames[4:])
        self.prepare()
        self.assertEqual(self.device.sent[0]['key'], 'ESC')
        self.assertEqual(self.device.sent[-1]['action'], 'click')

    def test_transient_missing_card_slow_icon_and_alternate(self):
        frames = [self.device.frame() for _ in range(30)]
        early = frames[22].copy()
        early[self.markers.regions['Claw'][0]] = 0
        self.device.frame = Mock(side_effect=[early] + frames[:22] + [early, early] + frames[22:])
        self.device.now = lambda: self.device.frame.call_count / 20
        self.spec['icons']['黏黏爪'] = ['Start', 'Claw']
        self.spec['equipped']['黏黏爪'] = ['Finish', 'Equipped']
        self.prepare()
        self.assertEqual(self.device.sent[-1]['point'], self.markers.regions['Claw'][2])

    def test_exit_card_without_outfit(self):
        self.spec['cards']['Card'] = '蒂多尼村'
        self.spec['enter'] = {
            '蒂多尼村': [{'action': 'key', 'key': 'ESC', 'before': ['Card'], 'after': ['Start']}]
        }
        self.spec['ready'] = 'Start'
        frames = list(self.device.frames)
        self.device.frames = iter(frames[:4] + frames[32:34])
        self.prepare()
        self.assertEqual(self.device.sent[0]['key'], 'ESC')

    def test_missing_final_pickup(self):
        frames = list(self.device.frames)
        self.device.frames = iter(frames[:-2] + frames[-4:-2] * 40)
        with self.assertRaisesRegex(TimeoutError, '拾取'):
            run(self.config, self.markers, self.device, Mock())
        self.assertEqual(len(self.device.sent), 6)

    def test_unverified_region(self):
        self.spec['checks']['蜗牛农场']['region'] = 'Start'
        frames = list(self.device.frames)
        self.device.frames = iter(frames[:32] + frames[30:32] * 40)
        with self.assertRaisesRegex(TimeoutError, '路线区域'):
            run(self.config, self.markers, self.device, Mock())
        self.assertNotIn('move', [s['action'] for s in self.device.sent])

    def test_incomplete_count_chain_rejected_before_wheel(self):
        self.spec['steps']['蜗牛农场'][0]['checkpoint'] = 40
        with self.assertRaisesRegex(ValueError, '计数节点缺失'):
            run(self.config, self.markers, self.device, Mock())
        self.assertFalse(self.device.sent)

    def test_no_action_when_execution_not_calibrated(self):
        del self.spec['steps']
        with self.assertRaisesRegex(ValueError, '缺少标定步骤'):
            pursue(self.config, self.markers, self.device, Mock(), require_run=True)
        self.assertEqual(self.device.sent, [])
