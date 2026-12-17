"""统一视觉定位流水线门面（VisionPipeline，零 OK-script 依赖）。

串联顺序：
  FramePacket
    -> MinimapPreprocessor (圆形去边与遮挡检测)
    -> HeadingEstimator    (角色朝向与角速度)
    -> MinimapLocator      (局部 ROI Tracking / 失锁全局 Re-sync + 仿射门控 + 2D 滤波)
    -> ConfidenceEvaluator + LocalizationRecoveryFSM (4 级置信度与递进恢复决策)
    -> VisionFrameResult

核心安全不变量：
  1. 当 LocalizationRecoveryFSM 发出 TRIGGER_FEATURE_RESYNC 时，闭环触发 MinimapLocator 全局重同步。
  2. 当置信度为 LOST 或 decision.is_pose_trusted == False 时，强制将输出 pose.coord 置为 None，
     严禁上游 Planner / Movement 误用任何伪造或不可信坐标。
  3. 100% 纯只读视觉推理，不执行任何键盘或鼠标操作。
"""
from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path
import time
from typing import Optional, Tuple, Union

import numpy as np

from core.contracts import (
    ConfidenceLevel,
    FramePacket,
    PoseEstimate,
    RecoveryState,
    VisionFrameResult,
)
from core.vision.confidence import (
    ACTION_TRIGGER_FEATURE_RESYNC,
    ConfidenceConfig,
    ConfidenceEvaluator,
    LocalizationRecoveryFSM,
    RecoveryConfig,
)
from core.vision.heading import HeadingConfig, HeadingEstimator
from core.vision.minimap_locator import (
    LocatorConfig,
    MapCoordinateTransform,
    MinimapLocator,
)
from core.vision.minimap_preprocess import MinimapConfig, MinimapPreprocessor


class VisionPipeline:
    """面向 Planner / Movement / Task 的统一只读视觉定位流水线门面。"""

    def __init__(
        self,
        region_map: Union[np.ndarray, str, Path],
        transform: Optional[MapCoordinateTransform] = None,
        minimap_config: Optional[MinimapConfig] = None,
        heading_config: Optional[HeadingConfig] = None,
        locator_config: Optional[LocatorConfig] = None,
        confidence_config: Optional[ConfidenceConfig] = None,
        recovery_config: Optional[RecoveryConfig] = None,
        preprocessor: Optional[MinimapPreprocessor] = None,
        heading_estimator: Optional[HeadingEstimator] = None,
        locator: Optional[MinimapLocator] = None,
        recovery_fsm: Optional[LocalizationRecoveryFSM] = None,
    ) -> None:
        self.transform = transform or MapCoordinateTransform()
        self.preprocessor = preprocessor or MinimapPreprocessor(minimap_config)
        self.heading_estimator = heading_estimator or HeadingEstimator(heading_config)
        self.locator = locator or MinimapLocator(
            region_map=region_map,
            transform=self.transform,
            config=locator_config,
        )
        evaluator = ConfidenceEvaluator(confidence_config)
        self.recovery_fsm = recovery_fsm or LocalizationRecoveryFSM(
            evaluator=evaluator,
            config=recovery_config,
        )
        self._last_trusted_px: Optional[Tuple[float, float]] = None
        self._last_trusted_vel: Tuple[float, float] = (0.0, 0.0)
        self._last_trusted_ts: Optional[float] = None

    def reset(self) -> None:
        """清空全部有状态子模块（小地图圆心缓存、朝向角速度、定位滤波器、置信度滞回与恢复状态机）。"""
        reset_pre = getattr(self.preprocessor, 'reset', None)
        if callable(reset_pre):
            reset_pre()
        self.heading_estimator.reset()
        self.locator.reset()
        self.recovery_fsm.reset()
        self._last_trusted_px = None
        self._last_trusted_vel = (0.0, 0.0)
        self._last_trusted_ts = None

    def _compute_innovation_px(self, pose: PoseEstimate, ts: float) -> Optional[float]:
        if (
            pose.coord is None
            or pose.tracking_mode == 'resync'
            or self._last_trusted_px is None
            or self._last_trusted_ts is None
        ):
            return None
        dt = max(0.0, min(1.0, ts - self._last_trusted_ts))
        pred_x = self._last_trusted_px[0] + self._last_trusted_vel[0] * dt
        pred_y = self._last_trusted_px[1] + self._last_trusted_vel[1] * dt
        obs_x, obs_y = self.transform.world_to_pixel(pose.coord)
        return math.hypot(obs_x - pred_x, obs_y - pred_y)

    def process_frame(self, packet: FramePacket) -> VisionFrameResult:
        """对单帧 FramePacket 执行完整视觉定位流水线并返回不可变 VisionFrameResult。"""
        t0 = time.perf_counter()
        ts = float(packet.timestamp_monotonic)

        # 1. 小地图裁剪与圆形去 UI 边框预处理
        patch = self.preprocessor.preprocess(packet)

        # 2. 角色朝向角与连续帧角速度估计
        heading = self.heading_estimator.estimate(patch, timestamp_monotonic=ts)

        # 3-5. 当状态机已锁存 CRITICAL_LOST 时直接短路，避免每帧白跑 _global_resync()
        if self.recovery_fsm.state == RecoveryState.CRITICAL_LOST:
            pose = PoseEstimate(
                coord=None,
                heading_deg=heading.heading_deg if heading is not None else None,
                confidence_level=ConfidenceLevel.LOST,
                score=0.0,
                motion_consistent=False,
                source='minimap_locator',
                timestamp_monotonic=ts,
                reason='critical_lost_latched',
                raw_match_score=0.0,
                affine_inlier_ratio=0.0,
                tracking_mode='lost',
                velocity_px_s=(0.0, 0.0),
                locate_ms=0.0,
            )
            decision = self.recovery_fsm.step(
                pose=pose,
                patch=patch,
                heading=heading,
                innovation_px=None,
                timestamp_monotonic=ts,
            )
        else:
            # 3. 连续帧小地图位置估计（Tracking / Re-sync + 仿射校验 + 2D 滤波）
            pose = self.locator.locate(patch, heading=heading, timestamp_monotonic=ts)
            innovation_px = self._compute_innovation_px(pose, ts)

            # 4. 多因子 4 级定位置信度与递进恢复状态机
            decision = self.recovery_fsm.step(
                pose=pose,
                patch=patch,
                heading=heading,
                innovation_px=innovation_px,
                timestamp_monotonic=ts,
            )

            # 5. 闭环响应该帧的 TRIGGER_FEATURE_RESYNC 指令（仅在非遮挡且本帧尚未执行过全局重同步时触发）
            already_resynced = bool(getattr(self.locator, 'last_locate_ran_global_resync', False))
            if (
                decision.recommended_action == ACTION_TRIGGER_FEATURE_RESYNC
                and not patch.is_occluded
                and not already_resynced
            ):
                self.locator.reset()
                resync_pose = self.locator.locate(patch, heading=heading, timestamp_monotonic=ts)
                if resync_pose.coord is not None and resync_pose.tracking_mode == 'resync':
                    pose = resync_pose
                    decision = self.recovery_fsm.step(
                        pose=pose,
                        patch=patch,
                        heading=heading,
                        innovation_px=None,
                        timestamp_monotonic=ts,
                        count_retry=False,
                    )

        # 6. 强安全约束：LOST 或不可信时绝不向下游暴露伪造坐标
        if decision.confidence_level == ConfidenceLevel.LOST or not decision.is_pose_trusted:
            safe_pose = replace(
                pose,
                coord=None,
                confidence_level=decision.confidence_level,
                score=decision.confidence_score,
                motion_consistent=False,
                reason=decision.reason or pose.reason,
            )
        else:
            safe_pose = replace(
                pose,
                confidence_level=decision.confidence_level,
                score=decision.confidence_score,
            )
            if safe_pose.coord is not None:
                self._last_trusted_px = self.transform.world_to_pixel(safe_pose.coord)
                self._last_trusted_vel = safe_pose.velocity_px_s
                self._last_trusted_ts = ts

        pipeline_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        total_ms = round(float(packet.capture_ms) + pipeline_ms, 3)
        return VisionFrameResult(
            frame_id=packet.frame_id,
            timestamp_monotonic=ts,
            pose=safe_pose,
            decision=decision,
            minimap_patch=patch,
            heading=heading,
            pipeline_ms=pipeline_ms,
            total_latency_ms=total_ms,
        )
