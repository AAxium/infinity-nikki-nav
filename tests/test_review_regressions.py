"""b967b31 审查中的离线反例。所有输入、回写都使用替身。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from core.app import _make_dry_run_frame
from core.task.collector import CollectionInteractor
from core.vision.collectible_detector import CollectibleDetector
from examples.build_flows import make
from start_flow import Replay, main, run
from tasks.visual_flow import load_profile


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.scene = _make_dry_run_frame()
        self.ready = _make_dry_run_frame('stardust', True)
        self.receipt = self.scene.copy()
        cv2.putText(self.receipt, 'Stardust +2', (12, 42), 0, 0.8, (245, 245, 245), 2)
        cv2.imencode('.png', self.receipt)[1].tofile(str(folder / 'receipt.png'))
        profile = json.loads(Path('configs/collectible_profiles.json').read_text(encoding='utf8'))
        profile['profiles']['stardust']['receipt'] = {
            'file': 'receipt.png',
            'rect': [10, 12, 180, 45],
            'quantity': 2,
        }
        config = folder / 'test.json'
        config.write_text(json.dumps(profile), encoding='utf8')
        detector = CollectibleDetector.from_profiles_json(config)
        self.detector = detector
        self.keys, self.resources = Mock(), Mock()
        self.keys.enforce_guard.return_value = self.keys.execute_command.return_value = True, 'ok'
        self.collector = CollectionInteractor(detector, self.keys, self.resources)

    def step(self, frame, t):
        return self.collector.step('node', 'stardust', frame, now_ts=t, expected_yield=9)

    def test_neither_colour_nor_prompt_alone_sends_input(self):
        self.step(_make_dry_run_frame('stardust'), 0)
        self.step(_make_dry_run_frame(None, True), 1)
        self.keys.execute_command.assert_not_called()

    def test_disappearance_or_black_frame_never_retries(self):
        for frame in [self.scene, np.zeros_like(self.scene), np.full_like(self.scene, 255)]:
            self.collector.reset()
            self.keys.reset_mock()
            self.step(self.ready, 0)
            self.step(frame, 1)
            self.step(frame, 3)
            self.keys.execute_command.assert_called_once()
            self.resources.mark_collected.assert_not_called()

    def test_receipt_must_be_fresh_stable_and_counted_once(self):
        old = self.ready.copy()
        old[:65] = self.receipt[:65]
        self.step(old, 0)
        self.keys.execute_command.assert_not_called()
        self.step(self.ready, 0.1)
        self.assertEqual(self.step(self.receipt, 0.2).actual_yield, 0)
        self.assertEqual(self.step(self.receipt, 0.3).actual_yield, 2)
        self.assertEqual(self.step(self.receipt, 0.4).actual_yield, 0)
        self.resources.mark_collected.assert_called_once()
        self.assertEqual(self.resources.mark_collected.call_args.kwargs['actual_yield'], 2)

    def test_missing_template_never_counts_estimate(self):
        self.detector.receipts.clear()
        self.step(self.ready, 0)
        self.assertEqual(self.step(self.scene, 0.2).actual_yield, 0)
        self.assertEqual(self.step(self.scene, 2.5).message, 'pickup_unconfirmed')
        self.resources.mark_collected.assert_not_called()

    def test_partial_evidence_does_not_retry_on_reappearance(self):
        self.step(self.ready, 0)
        self.step(self.receipt, 0.2)
        self.step(self.ready, 1)
        self.step(self.scene, 3)
        self.keys.execute_command.assert_called_once()
        self.resources.mark_collected.assert_not_called()


class FlowSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        make(cls.root / 'daily', daily=True)
        make(cls.root / 'pursuit', pursuit=True)

    def test_confirmation_alias_is_rejected_before_first_input(self):
        for key in ['task/拍照', 'return', 'sweep/完成一次幻境挑战']:
            cfg, m = load_profile(self.root / 'daily/profile.json')
            dev = Replay(self.root / 'daily/frames')
            m.regions['copy'] = m.regions['confirm']
            cfg['recipes'].setdefault(key, []).insert(
                0, {'action': 'click', 'target': 'copy', 'before': ['copy'], 'after': ['photo']}
            )
            with self.assertRaisesRegex(ValueError, '消费确认'):
                run(cfg, m, dev, Mock())
            self.assertFalse(dev.sent)

    def test_overlapping_pickup_and_finish_never_launch(self):
        cfg, m = load_profile(self.root / 'pursuit/profile.json')
        dev = Replay(self.root / 'pursuit/frames')
        (y, x), pic, pt = m.regions['Complete']
        m.regions['Pickup'] = ((y, slice(x.start + 2, x.stop)), pic[:, 2:], pt)
        with self.assertRaisesRegex(ValueError, '独立'):
            run(cfg, m, dev, Mock())
        self.assertFalse(dev.sent)

    def test_prepare_must_be_explicit(self):
        root = self.root / 'pursuit'
        cfg, m = load_profile(root / 'profile.json')
        del cfg['pursuit']['steps']
        dev = Replay(root / 'frames')
        with self.assertRaisesRegex(ValueError, '缺少标定步骤'):
            run(cfg, m, dev, Mock())
        self.assertFalse(dev.sent)
        path = root / 'prep.json'
        path.write_text(json.dumps(cfg), encoding='utf8')
        report = root / 'report.json'
        with patch('builtins.print'):
            self.assertEqual(
                main(
                    [str(path), '--replay', str(root / 'frames'), '--prepare-only', '--report', str(report)]
                ),
                0,
            )
        result = json.loads(report.read_text(encoding='utf8'))
        self.assertEqual(result['stage'], 'prepared')
        self.assertNotIn('move', [s['action'] for s in result['inputs']])
