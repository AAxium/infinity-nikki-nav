"""P1 阶段端到端验收测试：AST 零依赖门禁、VisionPipeline 全链路契约与离线基准阈值断言。"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.contracts import (  # noqa: E402
    ConfidenceLevel,
    FramePacket,
    NORM_HEIGHT,
    NORM_WIDTH,
    RecoveryState,
    VisionFrameResult,
)
from core.vision import (  # noqa: E402
    MapCoordinateTransform,
    RecoveryConfig,
    VisionPipeline,
)
from tools.eval_p1_vision import (  # noqa: E402
    _render_synthetic_frame,
    _wrap_packet,
    evaluate_offline_screenshots,
    evaluate_synthetic_benchmark,
)


class P1ZeroDependencyGateTest(unittest.TestCase):
    """AST 零依赖门禁：core/ 全部文件与 tools/eval_p1_vision.py 对 ok/pynput/PySide6 零导入。"""

    FORBIDDEN = {'ok', 'pynput', 'PySide6', 'shiboken6'}

    def test_core_and_eval_script_have_zero_forbidden_imports(self):
        targets = sorted((ROOT / 'core').rglob('*.py')) + [ROOT / 'tools' / 'eval_p1_vision.py']
        self.assertGreaterEqual(len(targets), 12)
        violations = []
        for path in targets:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in self.FORBIDDEN:
                            violations.append((str(path.relative_to(ROOT)), node.lineno, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in self.FORBIDDEN:
                        violations.append((str(path.relative_to(ROOT)), node.lineno, node.module))
        self.assertEqual([], violations, f'发现禁止依赖: {violations}')


class VisionPipelineContractTest(unittest.TestCase):
    """VisionPipeline 端到端契约、安全停车与单帧耗时 (< 20 ms) 验证。"""

    @classmethod
    def setUpClass(cls):
        cls.map_bgr = cv2.imread(str(ROOT / 'routes' / '_map-frame.png'))
        if cls.map_bgr is None:
            raise unittest.SkipTest('缺少 routes/_map-frame.png')

    def test_normal_noisy_occluded_and_recovery_contract(self):
        pipe = VisionPipeline(
            self.map_bgr,
            transform=MapCoordinateTransform(region_id='star_sea', origin_px=(537.0, 373.0)),
            recovery_config=RecoveryConfig(resample_max_frames=2, feature_resync_max_attempts=3, recovery_confirm_frames=2),
        )

        # 1. 正常与轻度噪声帧：Tracking 稳定、可信、耗时 < 20 ms
        for i in range(6):
            f = _render_synthetic_frame(self.map_bgr, 430.0 + i * 3.0, 240.0, 0.0, noise_std=2.5, seed=i + 1)
            res = pipe.process_frame(_wrap_packet(f, i + 1, 10.0 + i * 0.1))
            self.assertIsInstance(res, VisionFrameResult)
            self.assertEqual(i + 1, res.frame_id)
            self.assertIsNotNone(res.pose.coord)
            self.assertTrue(res.decision.is_pose_trusted)
            self.assertFalse(res.decision.should_halt_movement)
            self.assertEqual(RecoveryState.NORMAL_TRACKING, res.decision.recovery_state)
            if i >= 1:
                self.assertLess(res.pipeline_ms, 20.0, f'单帧流水线耗时超标: {res.pipeline_ms} ms')

        # 2. 遮挡失锁帧：必须立即停车且 pose.coord 严格置为 None
        white = np.full((NORM_HEIGHT, NORM_WIDTH, 3), 255, dtype=np.uint8)
        for k in range(3):
            res_occ = pipe.process_frame(_wrap_packet(white, 10 + k, 10.6 + k * 0.1))
            self.assertEqual(ConfidenceLevel.LOST, res_occ.decision.confidence_level)
            self.assertTrue(res_occ.decision.should_halt_movement)
            self.assertFalse(res_occ.decision.is_pose_trusted)
            self.assertIsNone(res_occ.pose.coord)

        # 3. 恢复正常帧：闭环恢复至 NORMAL_TRACKING 并解除停车
        recovered = False
        for i in range(6, 11):
            f = _render_synthetic_frame(self.map_bgr, 430.0 + i * 3.0, 240.0, 0.0, noise_std=2.0, seed=50 + i)
            res_rec = pipe.process_frame(_wrap_packet(f, 20 + i, 11.0 + (i - 6) * 0.1))
            if res_rec.decision.recovery_state == RecoveryState.NORMAL_TRACKING and not res_rec.decision.should_halt_movement:
                recovered = True
        self.assertTrue(recovered)


class P1OfflineBenchmarkAcceptanceTest(unittest.TestCase):
    """P1 离线量化基准验收门禁。"""

    def test_synthetic_multi_scenario_meets_acceptance_gates(self):
        stats = evaluate_synthetic_benchmark()
        self.assertGreaterEqual(stats['localization_success_rate'], 0.98)
        self.assertLess(stats['mean_pos_err_px'], 3.0)
        self.assertLess(stats['mean_heading_err_deg'], 3.0)
        self.assertEqual(1.0, stats['low_conf_halt_rate'])
        self.assertEqual(1.0, stats['lost_coord_null_rate'])
        self.assertEqual(1.0, stats['anomaly_recovery_success_rate'])
        self.assertLess(stats['mean_pipeline_ms'], 20.0)

    def test_offline_real_screenshots_evaluation_runs_cleanly(self):
        stats = evaluate_offline_screenshots()
        self.assertGreaterEqual(stats['total_evaluated'], 1)
        self.assertGreaterEqual(stats['minimap_heading_detected_count'], 1)
        self.assertIn('未验证', stats['world_coord_ground_truth_status'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
