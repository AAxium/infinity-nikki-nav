"""P1-04 单元测试：多因子 4 级定位置信度评估、滞回防抖、递进恢复状态机与 P1 全链路串联。

覆盖：
  1. AST 纯度检查：core/ 零 ok / pynput / PySide6 / shiboken6 导入；confidence.py 零键鼠/Win32 导入。
  2. 4 级置信度分级（HIGH / MEDIUM / LOW / LOST）与滞回防抖验证。
  3. 安全停车铁律（LOW/LOST 或非 NORMAL_TRACKING 恒置 should_halt_movement=True；LOST 恒置 is_pose_trusted=False）。
  4. 严格 5 态递进跃迁：NORMAL_TRACKING -> SHORT_RESAMPLE -> FEATURE_RESYNC -> MAP_CHECK_REQUESTED -> CRITICAL_LOST。
  5. 大地图校核冷却与重试上限限流保护；连续 HIGH 帧平滑恢复至 NORMAL_TRACKING。
  6. P1 全链路端到端串联（MinimapPreprocessor -> HeadingEstimator -> MinimapLocator -> ConfidenceEvaluator -> LocalizationRecoveryFSM）。
"""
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
    HeadingEstimate,
    MinimapPatch,
    NORM_HEIGHT,
    NORM_WIDTH,
    PoseEstimate,
    RecoveryState,
    WorldCoord,
)
from core.vision import (  # noqa: E402
    ACTION_CONTINUE,
    ACTION_ESCALATE_CRITICAL_LOST,
    ACTION_HALT_AND_RESAMPLE,
    ACTION_REQUEST_SINGLE_MAP_CHECK,
    ACTION_TRIGGER_FEATURE_RESYNC,
    ConfidenceConfig,
    ConfidenceEvaluator,
    HeadingEstimator,
    LocalizationRecoveryFSM,
    MapCoordinateTransform,
    MinimapLocator,
    MinimapPreprocessor,
    RecoveryConfig,
)
from tests.test_p1_03_minimap_locator import (  # noqa: E402
    _build_50_frame_trajectory,
    _render_minimap_on_frame,
)


def _make_pose(
    *,
    coord: WorldCoord | None = WorldCoord('star_sea', 10.0, -20.0),
    match_score: float = 0.90,
    inlier_ratio: float = 0.85,
    motion_consistent: bool = True,
    tracking_mode: str = 'tracking',
    heading_deg: float | None = 45.0,
    ts: float = 100.0,
) -> PoseEstimate:
    return PoseEstimate(
        coord=coord,
        heading_deg=heading_deg,
        confidence_level=ConfidenceLevel.HIGH if coord is not None else ConfidenceLevel.LOST,
        score=match_score,
        motion_consistent=motion_consistent,
        source='minimap_tracking',
        timestamp_monotonic=ts,
        reason='ok' if coord is not None else 'lost',
        raw_match_score=match_score,
        affine_inlier_ratio=inlier_ratio,
        tracking_mode=tracking_mode,
    )


def _make_patch(occ_ratio: float = 0.02, occluded: bool = False) -> MinimapPatch:
    empty = np.zeros((106, 106, 3), dtype=np.uint8)
    gray = np.zeros((106, 106), dtype=np.uint8)
    mask = np.full((106, 106), 255, dtype=np.uint8)
    return MinimapPatch(
        center_norm=(90.0, 60.0),
        radius_px=53,
        crop_bgr=empty,
        crop_gray=gray,
        terrain_mask=mask,
        ui_occluded_ratio=occ_ratio,
        is_occluded=occluded,
    )


class P104PurityAstTest(unittest.TestCase):
    """AST 纯度守卫：core/ 零禁止依赖，且 confidence.py 严禁直接触发键鼠/Win32。"""

    FORBIDDEN = {'ok', 'pynput', 'PySide6', 'shiboken6'}

    def test_core_zero_forbidden_imports_and_no_input_in_confidence(self):
        py_files = sorted((ROOT / 'core').rglob('*.py'))
        violations = []
        for path in py_files:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in self.FORBIDDEN:
                            violations.append((str(path.relative_to(ROOT)), alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in self.FORBIDDEN:
                        violations.append((str(path.relative_to(ROOT)), node.module))
        self.assertEqual([], violations)

        conf_tree = ast.parse((ROOT / 'core' / 'vision' / 'confidence.py').read_text(encoding='utf-8'))
        no_io = {'ctypes', 'win32gui', 'win32api', 'win32con', 'core.input_ctrl'}
        io_hits = []
        for node in ast.walk(conf_tree):
            if isinstance(node, ast.Import):
                io_hits.extend(a.name for a in node.names if a.name.split('.')[0] in no_io)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in no_io or node.module.split('.')[0] in no_io:
                    io_hits.append(node.module)
        self.assertEqual([], io_hits)


class ConfidenceEvaluatorTest(unittest.TestCase):
    """4 级置信度分级与滞回防抖测试。"""

    def test_four_tier_grading_and_hysteresis(self):
        ev = ConfidenceEvaluator(ConfidenceConfig(high_threshold=0.74, hysteresis_margin=0.04))
        good_hd = HeadingEstimate(heading_deg=45.0, heading_confidence=0.90)

        # 1. HIGH
        lvl, score, _ = ev.evaluate(_make_pose(match_score=0.90, inlier_ratio=0.88), _make_patch(0.02), good_hd, innovation_px=1.0)
        self.assertEqual(ConfidenceLevel.HIGH, lvl)
        self.assertGreaterEqual(score, 0.80)

        # 2. 临界滞回防抖：刚处于 HIGH 时轻微跌落到 ~0.72（仍在 0.74 - 0.04 = 0.70 之上），保持 HIGH 不抖动
        lvl_hyst, score_hyst, _ = ev.evaluate(
            _make_pose(match_score=0.68, inlier_ratio=0.65),
            _make_patch(0.05),
            HeadingEstimate(heading_deg=45.0, heading_confidence=0.70),
            innovation_px=2.5,
        )
        self.assertGreaterEqual(score_hyst, 0.70)
        self.assertLess(score_hyst, 0.74)
        self.assertEqual(ConfidenceLevel.HIGH, lvl_hyst)

        # 3. MEDIUM（明显下降至中等区间）
        lvl_med, score_med, _ = ev.evaluate(
            _make_pose(match_score=0.58, inlier_ratio=0.50),
            _make_patch(0.12),
            HeadingEstimate(heading_deg=45.0, heading_confidence=0.50),
            innovation_px=5.5,
        )
        self.assertEqual(ConfidenceLevel.MEDIUM, lvl_med)
        self.assertLess(score_med, 0.70)

        # 4. LOW（仿射不一致或预测残差超限）
        lvl_low, _, _ = ev.evaluate(
            _make_pose(match_score=0.65, inlier_ratio=0.20, motion_consistent=False, tracking_mode='rejected'),
            _make_patch(0.05),
            good_hd,
            innovation_px=18.0,
        )
        self.assertEqual(ConfidenceLevel.LOW, lvl_low)

        # 5. LOST（小地图遮挡或无坐标）
        lvl_lost, score_lost, _ = ev.evaluate(_make_pose(), _make_patch(occ_ratio=0.60, occluded=True), good_hd)
        self.assertEqual(ConfidenceLevel.LOST, lvl_lost)
        self.assertEqual(0.0, score_lost)


class LocalizationRecoveryFSMTest(unittest.TestCase):
    """递进恢复状态机跃迁、冷却限流、安全停车铁律与平滑恢复测试。"""

    def test_progressive_escalation_and_map_check_cooldown(self):
        cfg = RecoveryConfig(
            resample_max_frames=2,
            feature_resync_max_attempts=2,
            map_check_cooldown_sec=15.0,
            map_check_max_retries=1,
            recovery_confirm_frames=2,
        )
        fsm = LocalizationRecoveryFSM(config=cfg)
        lost_pose = _make_pose(coord=None, match_score=0.0, tracking_mode='lost')
        occ_patch = _make_patch(occ_ratio=0.95, occluded=True)

        # 初始正常帧
        d0 = fsm.step(_make_pose(ts=10.0), _make_patch(0.01), timestamp_monotonic=10.0)
        self.assertEqual(RecoveryState.NORMAL_TRACKING, d0.recovery_state)
        self.assertFalse(d0.should_halt_movement)
        self.assertTrue(d0.is_pose_trusted)
        self.assertEqual(ACTION_CONTINUE, d0.recommended_action)

        # 失锁第 1~2 帧：立即停车进入 SHORT_RESAMPLE
        d1 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=11.0)
        self.assertEqual(RecoveryState.SHORT_RESAMPLE, d1.recovery_state)
        self.assertTrue(d1.should_halt_movement)
        self.assertFalse(d1.is_pose_trusted)
        self.assertEqual(ACTION_HALT_AND_RESAMPLE, d1.recommended_action)

        d2 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=11.2)
        self.assertEqual(RecoveryState.SHORT_RESAMPLE, d2.recovery_state)
        self.assertTrue(d2.should_halt_movement)

        # 超过 resample_max_frames=2 -> 升级至 FEATURE_RESYNC（尝试 1/2、2/2）
        d3 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=11.4)
        self.assertEqual(RecoveryState.FEATURE_RESYNC, d3.recovery_state)
        self.assertEqual(ACTION_TRIGGER_FEATURE_RESYNC, d3.recommended_action)
        self.assertTrue(d3.should_halt_movement)

        d4 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=11.6)
        self.assertEqual(RecoveryState.FEATURE_RESYNC, d4.recovery_state)
        self.assertEqual(ACTION_TRIGGER_FEATURE_RESYNC, d4.recommended_action)

        # 特征重同步失败超限 -> 首次允许发出受控单次大地图校核请求
        d5 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=12.0)
        self.assertEqual(RecoveryState.MAP_CHECK_REQUESTED, d5.recovery_state)
        self.assertEqual(ACTION_REQUEST_SINGLE_MAP_CHECK, d5.recommended_action)
        self.assertTrue(d5.should_halt_movement)
        self.assertEqual(1, fsm.map_check_request_count)

        # 重试上限（1 次）已耗尽仍失锁 -> 升级为 CRITICAL_LOST 并锁存
        d6 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=13.0)
        self.assertEqual(RecoveryState.CRITICAL_LOST, d6.recovery_state)
        self.assertEqual(ACTION_ESCALATE_CRITICAL_LOST, d6.recommended_action)
        self.assertTrue(d6.should_halt_movement)
        self.assertFalse(d6.is_pose_trusted)

        # CRITICAL_LOST 锁存：即便后续给 HIGH 帧，未经 reset() 也不自动退出
        d7 = fsm.step(_make_pose(ts=14.0), _make_patch(0.01), timestamp_monotonic=14.0)
        self.assertEqual(RecoveryState.CRITICAL_LOST, d7.recovery_state)
        self.assertTrue(d7.should_halt_movement)
        self.assertFalse(d7.is_pose_trusted)

    def test_map_check_cooldown_blocks_frequent_requests(self):
        cfg = RecoveryConfig(
            resample_max_frames=1,
            feature_resync_max_attempts=1,
            map_check_cooldown_sec=20.0,
            map_check_max_retries=2,
        )
        fsm = LocalizationRecoveryFSM(config=cfg)
        lost_pose = _make_pose(coord=None, match_score=0.0, tracking_mode='lost')
        occ_patch = _make_patch(occ_ratio=0.95, occluded=True)

        # 快速递进到第 1 次大地图请求（t=100.0）
        fsm.step(lost_pose, occ_patch, timestamp_monotonic=99.0)  # SHORT_RESAMPLE
        fsm.step(lost_pose, occ_patch, timestamp_monotonic=99.5)  # FEATURE_RESYNC
        d_req1 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=100.0)
        self.assertEqual(ACTION_REQUEST_SINGLE_MAP_CHECK, d_req1.recommended_action)
        self.assertEqual(1, fsm.map_check_request_count)

        # 冷却期内（t=105.0，仅过 5s < 20s）：严禁再次发出大地图请求
        d_cool = fsm.step(lost_pose, occ_patch, timestamp_monotonic=105.0)
        self.assertNotEqual(ACTION_REQUEST_SINGLE_MAP_CHECK, d_cool.recommended_action)
        self.assertTrue(d_cool.should_halt_movement)
        self.assertIn('cooldown', d_cool.reason)
        self.assertEqual(1, fsm.map_check_request_count)

        # 冷却期满（t=121.0 >= 120.0）：允许第 2 次单次请求
        d_req2 = fsm.step(lost_pose, occ_patch, timestamp_monotonic=121.0)
        self.assertEqual(ACTION_REQUEST_SINGLE_MAP_CHECK, d_req2.recommended_action)
        self.assertEqual(2, fsm.map_check_request_count)

    def test_smooth_recovery_from_short_resample_and_feature_resync(self):
        cfg = RecoveryConfig(resample_max_frames=2, feature_resync_max_attempts=2, recovery_confirm_frames=2)
        fsm = LocalizationRecoveryFSM(config=cfg)
        lost_pose = _make_pose(coord=None, match_score=0.0, tracking_mode='lost')
        good_pose = _make_pose(match_score=0.92, inlier_ratio=0.90)
        good_hd = HeadingEstimate(heading_deg=45.0, heading_confidence=0.90)

        # 推入 FEATURE_RESYNC
        fsm.step(lost_pose, _make_patch(0.9, True), timestamp_monotonic=10.0)
        fsm.step(lost_pose, _make_patch(0.9, True), timestamp_monotonic=10.2)
        d_resync = fsm.step(lost_pose, _make_patch(0.9, True), timestamp_monotonic=10.4)
        self.assertEqual(RecoveryState.FEATURE_RESYNC, d_resync.recovery_state)

        # 第 1 帧 HIGH：仍在确认恢复中（保持停车）
        d_h1 = fsm.step(good_pose, _make_patch(0.01, False), good_hd, timestamp_monotonic=10.6)
        self.assertTrue(d_h1.should_halt_movement)
        self.assertEqual(RecoveryState.FEATURE_RESYNC, d_h1.recovery_state)

        # 第 2 帧连续 HIGH：平滑恢复至 NORMAL_TRACKING 并解除停车
        d_h2 = fsm.step(good_pose, _make_patch(0.01, False), good_hd, timestamp_monotonic=10.8)
        self.assertEqual(RecoveryState.NORMAL_TRACKING, d_h2.recovery_state)
        self.assertFalse(d_h2.should_halt_movement)
        self.assertTrue(d_h2.is_pose_trusted)
        self.assertEqual(ACTION_CONTINUE, d_h2.recommended_action)


class P1FullPipelineEndToEndTest(unittest.TestCase):
    """P1 全链路端到端串联测试：正常行进 -> 4 帧遮挡失锁 -> 恢复可见并自动解除停车。"""

    def test_end_to_end_normal_occlusion_recovery(self):
        map_bgr = cv2.imread(str(ROOT / 'routes' / '_map-frame.png'))
        if map_bgr is None:
            self.skipTest('缺少 routes/_map-frame.png')

        traj = _build_50_frame_trajectory()[:15]
        pre = MinimapPreprocessor()
        hd = HeadingEstimator()
        tf = MapCoordinateTransform(region_id='star_sea', origin_px=(537.0, 373.0))
        loc = MinimapLocator(map_bgr, transform=tf)
        fsm = LocalizationRecoveryFSM(
            config=RecoveryConfig(resample_max_frames=2, feature_resync_max_attempts=3, recovery_confirm_frames=2)
        )

        # 阶段 1：前 6 帧正常行进 -> 稳定在 NORMAL_TRACKING 且允许移动
        for idx in range(6):
            gx, gy, hdeg = traj[idx]
            ts = 500.0 + idx * 0.1
            patch = pre.preprocess(_render_minimap_on_frame(map_bgr, gx, gy, hdeg, noise_std=1.5, seed=idx + 1))
            h_est = hd.estimate(patch, timestamp_monotonic=ts)
            pose = loc.locate(patch, heading=h_est, timestamp_monotonic=ts)
            dec = fsm.step(pose, patch=patch, heading=h_est, timestamp_monotonic=ts)
            self.assertEqual(RecoveryState.NORMAL_TRACKING, dec.recovery_state)
            self.assertFalse(dec.should_halt_movement)
            self.assertTrue(dec.is_pose_trusted)

        # 阶段 2：遭遇 4 帧全白遮挡 -> 必须立即停车、不可信、并递进至 FEATURE_RESYNC
        white = np.full((NORM_HEIGHT, NORM_WIDTH, 3), 255, dtype=np.uint8)
        occ_states = []
        for k in range(4):
            ts = 500.6 + k * 0.1
            patch = pre.preprocess(white)
            h_est = hd.estimate(patch, timestamp_monotonic=ts)
            pose = loc.locate(patch, heading=h_est, timestamp_monotonic=ts)
            dec = fsm.step(pose, patch=patch, heading=h_est, timestamp_monotonic=ts)
            self.assertTrue(dec.should_halt_movement)
            self.assertFalse(dec.is_pose_trusted)
            occ_states.append(dec.recovery_state)
        self.assertEqual(RecoveryState.SHORT_RESAMPLE, occ_states[0])
        self.assertEqual(RecoveryState.FEATURE_RESYNC, occ_states[-1])

        # 阶段 3：遮挡结束，恢复 5 帧正常画面 -> MinimapLocator 自动 Re-sync，FSM 平滑回到 NORMAL_TRACKING
        recovered = False
        for idx in range(6, 11):
            gx, gy, hdeg = traj[idx]
            ts = 501.0 + (idx - 6) * 0.1
            patch = pre.preprocess(_render_minimap_on_frame(map_bgr, gx, gy, hdeg, noise_std=1.5, seed=idx + 20))
            h_est = hd.estimate(patch, timestamp_monotonic=ts)
            pose = loc.locate(patch, heading=h_est, timestamp_monotonic=ts)
            dec = fsm.step(pose, patch=patch, heading=h_est, timestamp_monotonic=ts)
            if dec.recovery_state == RecoveryState.NORMAL_TRACKING and not dec.should_halt_movement:
                recovered = True
        self.assertTrue(recovered, f'遮挡结束后未平滑恢复至 NORMAL_TRACKING，当前状态={fsm.state}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
