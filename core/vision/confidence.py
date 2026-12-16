"""多因子 4 级定位置信度评估器与定位失败递进恢复状态机（零 OK-script 依赖）。

核心铁律：
  1. 低置信度立即停车：只要 confidence_level 为 LOW/LOST，或 recovery_state != NORMAL_TRACKING，
     LocalizationDecision.should_halt_movement 必须恒为 True。
  2. 严禁伪造坐标：LOST / CRITICAL_LOST 时 is_pose_trusted 恒为 False。
  3. 严格限流大地图校核：仅在短时重采样与全局特征重同步均失败后，且满足冷却时间与滑动窗口
     次数上限时，才向上游发出单次 REQUEST_SINGLE_MAP_CHECK 信号（本模块不执行任何物理按键）。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import time
from typing import Deque, Optional, Tuple

from core.contracts import (
    ConfidenceLevel,
    HeadingEstimate,
    LocalizationDecision,
    MinimapPatch,
    PoseEstimate,
    RecoveryState,
)

ACTION_CONTINUE = 'CONTINUE'
ACTION_HALT_AND_RESAMPLE = 'HALT_AND_RESAMPLE'
ACTION_TRIGGER_FEATURE_RESYNC = 'TRIGGER_FEATURE_RESYNC'
ACTION_REQUEST_SINGLE_MAP_CHECK = 'REQUEST_SINGLE_MAP_CHECK'
ACTION_ESCALATE_CRITICAL_LOST = 'ESCALATE_CRITICAL_LOST'


@dataclass(frozen=True)
class ConfidenceConfig:
    """多因子定位置信度评估权重、门限与滞回防抖配置。"""

    w_match: float = 0.45
    w_affine: float = 0.20
    w_heading: float = 0.15
    w_occlusion: float = 0.10
    w_innovation: float = 0.10

    occlusion_lost_threshold: float = 0.45     # 遮挡超此比例直接判为 LOST
    max_innovation_px: float = 12.0            # 预测-观测残差上限
    high_threshold: float = 0.74
    medium_threshold: float = 0.50
    low_threshold: float = 0.24
    hysteresis_margin: float = 0.04            # 临界滞回带宽，抑制单帧抖动
    degraded_frames_for_lost: int = 4          # 连续 LOW 超过此帧数升级为 LOST


class ConfidenceEvaluator:
    """融合匹配分、仿射内点率、朝向置信度、UI 遮挡比与预测残差的 4 级置信度评估器。"""

    def __init__(self, config: Optional[ConfidenceConfig] = None) -> None:
        self.config = config or ConfidenceConfig()
        self._last_level: Optional[ConfidenceLevel] = None
        self._consecutive_low: int = 0

    def reset(self) -> None:
        self._last_level = None
        self._consecutive_low = 0

    @property
    def consecutive_low_frames(self) -> int:
        return self._consecutive_low

    def evaluate(
        self,
        pose: PoseEstimate,
        patch: Optional[MinimapPatch] = None,
        heading: Optional[HeadingEstimate] = None,
        innovation_px: Optional[float] = None,
    ) -> Tuple[ConfidenceLevel, float, str]:
        """计算综合连续置信度 [0.0, 1.0] 与离散 4 级置信度等级。"""
        cfg = self.config
        ui_occ = float(patch.ui_occluded_ratio) if patch is not None else 0.0
        patch_occluded = bool(patch.is_occluded) if patch is not None else False

        # 1. 硬性 LOST 条件：遮挡超限、无坐标输出或底层明确失锁
        if patch_occluded or ui_occ >= cfg.occlusion_lost_threshold:
            self._last_level = ConfidenceLevel.LOST
            self._consecutive_low += 1
            return ConfidenceLevel.LOST, 0.0, f'ui_occluded:{ui_occ:.2f}'

        if pose.coord is None or pose.tracking_mode in ('occluded', 'lost'):
            self._last_level = ConfidenceLevel.LOST
            self._consecutive_low += 1
            return ConfidenceLevel.LOST, 0.0, pose.reason or 'pose_lost'

        # 2. 归一化各因子至 [0.0, 1.0]
        match_score = max(0.0, min(1.0, float(pose.raw_match_score or pose.score)))

        # 冷启动 Re-sync 或首帧无前帧光流时，不因 affine_inlier_ratio=0 而错误惩罚
        if pose.tracking_mode == 'resync':
            affine_term = max(0.75, min(1.0, float(pose.affine_inlier_ratio) or 0.80))
        elif pose.affine_inlier_ratio > 0.0:
            affine_term = max(0.0, min(1.0, float(pose.affine_inlier_ratio)))
        else:
            affine_term = 0.70 if pose.motion_consistent else 0.0

        heading_term = (
            max(0.0, min(1.0, float(heading.heading_confidence)))
            if heading is not None
            else (0.75 if pose.heading_deg is not None else 0.50)
        )
        occlusion_term = max(0.0, min(1.0, 1.0 - ui_occ / max(1e-6, cfg.occlusion_lost_threshold)))

        innov_exceeded = False
        if innovation_px is not None:
            innov = max(0.0, float(innovation_px))
            innov_exceeded = innov > cfg.max_innovation_px
            innovation_term = max(0.0, 1.0 - innov / max(1e-6, cfg.max_innovation_px))
        else:
            innovation_term = 1.0 if pose.motion_consistent else 0.2

        raw_score = (
            cfg.w_match * match_score
            + cfg.w_affine * affine_term
            + cfg.w_heading * heading_term
            + cfg.w_occlusion * occlusion_term
            + cfg.w_innovation * innovation_term
        )
        score = round(max(0.0, min(1.0, raw_score)), 4)

        # 3. 门控降级：仿射不一致、被步长门控拒绝或残差超限时最高只能为 LOW
        force_low = (
            (not pose.motion_consistent)
            or pose.tracking_mode == 'rejected'
            or innov_exceeded
            or match_score < 0.45
        )
        if force_low:
            score = min(score, round(cfg.medium_threshold - 0.05, 4))

        # 4. 带滞回防抖的 4 级离散映射
        h_th = cfg.high_threshold
        m_th = cfg.medium_threshold
        l_th = cfg.low_threshold
        margin = cfg.hysteresis_margin

        if self._last_level == ConfidenceLevel.HIGH:
            h_th -= margin
        elif self._last_level == ConfidenceLevel.MEDIUM:
            h_th += margin
            m_th -= margin
        elif self._last_level in (ConfidenceLevel.LOW, ConfidenceLevel.LOST):
            m_th += margin

        reason = 'ok'
        if force_low:
            level = ConfidenceLevel.LOW if score >= l_th else ConfidenceLevel.LOST
            reason = (
                f'innovation_exceeded:{innovation_px:.1f}px'
                if innov_exceeded and innovation_px is not None
                else (pose.reason or 'motion_or_match_degraded')
            )
        elif score >= h_th:
            level = ConfidenceLevel.HIGH
        elif score >= m_th:
            level = ConfidenceLevel.MEDIUM
            reason = 'moderate_confidence'
        elif score >= l_th:
            level = ConfidenceLevel.LOW
            reason = 'low_confidence'
        else:
            level = ConfidenceLevel.LOST
            reason = 'score_below_lost_threshold'

        # 连续 LOW 计数与升级逻辑
        if level in (ConfidenceLevel.LOW, ConfidenceLevel.LOST):
            self._consecutive_low += 1
            if level == ConfidenceLevel.LOW and self._consecutive_low >= cfg.degraded_frames_for_lost:
                level = ConfidenceLevel.LOST
                reason = f'prolonged_low_confidence:{self._consecutive_low}'
        else:
            self._consecutive_low = 0

        self._last_level = level
        return level, score, reason


@dataclass(frozen=True)
class RecoveryConfig:
    """定位失败递进恢复状态机配置（含大地图校核冷却与滑窗限流）。"""

    resample_max_frames: int = 3               # SHORT_RESAMPLE 最多停留帧数
    feature_resync_max_attempts: int = 2       # FEATURE_RESYNC 最多尝试次数
    map_check_cooldown_sec: float = 15.0       # 两次大地图校核最小冷却间隔（秒）
    map_check_window_sec: float = 120.0        # 滑动时间窗口长度（秒）
    map_check_max_in_window: int = 3           # 滑动窗口内最大允许大地图校核次数
    map_check_max_retries: int = 2             # 单次失锁周期内大地图校核最大次数
    recovery_confirm_frames: int = 2           # 从异常态恢复至 NORMAL_TRACKING 所需连续 HIGH 帧数


class LocalizationRecoveryFSM:
    """定位失败递进恢复状态机（纯决策，不执行任何物理键鼠操作）。"""

    def __init__(
        self,
        evaluator: Optional[ConfidenceEvaluator] = None,
        config: Optional[RecoveryConfig] = None,
    ) -> None:
        self.evaluator = evaluator or ConfidenceEvaluator()
        self.config = config or RecoveryConfig()
        self._state: RecoveryState = RecoveryState.NORMAL_TRACKING
        self._resample_frames: int = 0
        self._resync_attempts: int = 0
        self._map_check_retries: int = 0
        self._consecutive_high: int = 0
        self._map_check_timestamps: Deque[float] = deque()
        self._map_check_emitted_for_current: bool = False

    @property
    def state(self) -> RecoveryState:
        return self._state

    @property
    def map_check_request_count(self) -> int:
        return len(self._map_check_timestamps)

    def reset(self) -> None:
        """人工确认恢复或重置任务时清空状态机与评估器。"""
        self.evaluator.reset()
        self._state = RecoveryState.NORMAL_TRACKING
        self._resample_frames = 0
        self._resync_attempts = 0
        self._map_check_retries = 0
        self._consecutive_high = 0
        self._map_check_emitted_for_current = False

    def _prune_window(self, now: float) -> None:
        cutoff = now - self.config.map_check_window_sec
        while self._map_check_timestamps and self._map_check_timestamps[0] < cutoff:
            self._map_check_timestamps.popleft()

    def _can_request_map_check(self, now: float) -> Tuple[bool, str]:
        self._prune_window(now)
        if self._map_check_retries >= self.config.map_check_max_retries:
            return False, 'map_check_retries_exhausted'
        if len(self._map_check_timestamps) >= self.config.map_check_max_in_window:
            return False, 'map_check_window_quota_exceeded'
        if self._map_check_timestamps:
            elapsed = now - self._map_check_timestamps[-1]
            if elapsed < self.config.map_check_cooldown_sec:
                return False, f'map_check_cooldown_active:{elapsed:.1f}s'
        return True, 'allowed'

    def _build_decision(
        self,
        level: ConfidenceLevel,
        score: float,
        pose: PoseEstimate,
        action: str,
        reason: str,
        ts: float,
    ) -> LocalizationDecision:
        # 强制执行两条硬性安全铁律
        halt = (level in (ConfidenceLevel.LOW, ConfidenceLevel.LOST)) or (
            self._state != RecoveryState.NORMAL_TRACKING
        )
        trusted = (
            level != ConfidenceLevel.LOST
            and pose.coord is not None
            and self._state != RecoveryState.CRITICAL_LOST
        )
        return LocalizationDecision(
            confidence_level=level,
            confidence_score=score,
            recovery_state=self._state,
            should_halt_movement=halt,
            is_pose_trusted=trusted,
            recommended_action=action,
            reason=reason,
            timestamp_monotonic=ts,
        )

    def step(
        self,
        pose: PoseEstimate,
        patch: Optional[MinimapPatch] = None,
        heading: Optional[HeadingEstimate] = None,
        innovation_px: Optional[float] = None,
        timestamp_monotonic: Optional[float] = None,
        *,
        count_retry: bool = True,
    ) -> LocalizationDecision:
        """根据当前帧定位观测推进恢复状态机并返回结构化决策。"""
        ts = (
            float(timestamp_monotonic)
            if timestamp_monotonic is not None
            else (pose.timestamp_monotonic or time.monotonic())
        )
        level, score, eval_reason = self.evaluator.evaluate(
            pose, patch=patch, heading=heading, innovation_px=innovation_px
        )
        cfg = self.config

        # 1. CRITICAL_LOST 为锁存终态，必须显式 reset() 才可退出
        if self._state == RecoveryState.CRITICAL_LOST:
            return self._build_decision(
                level, score, pose, ACTION_ESCALATE_CRITICAL_LOST, 'critical_lost_latched', ts
            )

        # 2. 更新连续 HIGH 恢复确认计数
        if level == ConfidenceLevel.HIGH:
            self._consecutive_high += 1
        else:
            self._consecutive_high = 0

        # 3. 处于恢复态时：收到连续 HIGH 达标帧数即平滑恢复至 NORMAL_TRACKING
        if self._state != RecoveryState.NORMAL_TRACKING and self._consecutive_high >= cfg.recovery_confirm_frames:
            self._state = RecoveryState.NORMAL_TRACKING
            self._resample_frames = 0
            self._resync_attempts = 0
            self._map_check_retries = 0
            self._map_check_emitted_for_current = False
            return self._build_decision(
                level, score, pose, ACTION_CONTINUE, 'recovered_to_normal_tracking', ts
            )

        # 4. 分状态递进跃迁
        if self._state == RecoveryState.NORMAL_TRACKING:
            if level in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM):
                return self._build_decision(level, score, pose, ACTION_CONTINUE, eval_reason, ts)
            # 刚跌入 LOW / LOST -> 立即停车并进入 SHORT_RESAMPLE
            self._state = RecoveryState.SHORT_RESAMPLE
            self._resample_frames = 1
            return self._build_decision(
                level, score, pose, ACTION_HALT_AND_RESAMPLE, f'enter_short_resample:{eval_reason}', ts
            )

        if self._state == RecoveryState.SHORT_RESAMPLE:
            if level == ConfidenceLevel.HIGH:
                return self._build_decision(
                    level, score, pose, ACTION_HALT_AND_RESAMPLE, 'confirming_high_recovery', ts
                )
            self._resample_frames += 1
            if self._resample_frames > cfg.resample_max_frames:
                self._state = RecoveryState.FEATURE_RESYNC
                self._resync_attempts = 1
                return self._build_decision(
                    level, score, pose, ACTION_TRIGGER_FEATURE_RESYNC, f'escalate_feature_resync:{eval_reason}', ts
                )
            return self._build_decision(
                level, score, pose, ACTION_HALT_AND_RESAMPLE, f'resampling:{self._resample_frames}/{cfg.resample_max_frames}', ts
            )

        if self._state == RecoveryState.FEATURE_RESYNC:
            if level == ConfidenceLevel.HIGH:
                return self._build_decision(
                    level, score, pose, ACTION_HALT_AND_RESAMPLE, 'confirming_resync_recovery', ts
                )
            if not count_retry:
                if level == ConfidenceLevel.MEDIUM:
                    return self._build_decision(
                        level, score, pose, ACTION_HALT_AND_RESAMPLE, 'confirming_resync_recovery_medium', ts
                    )
                return self._build_decision(
                    level, score, pose, ACTION_HALT_AND_RESAMPLE, f'resync_retry_unconfirmed:{eval_reason}', ts
                )
            self._resync_attempts += 1
            if self._resync_attempts > cfg.feature_resync_max_attempts:
                allowed, gate_reason = self._can_request_map_check(ts)
                if allowed:
                    self._state = RecoveryState.MAP_CHECK_REQUESTED
                    self._map_check_retries += 1
                    self._map_check_timestamps.append(ts)
                    self._map_check_emitted_for_current = True
                    return self._build_decision(
                        level, score, pose, ACTION_REQUEST_SINGLE_MAP_CHECK, 'escalate_single_map_check', ts
                    )
                if gate_reason == 'map_check_retries_exhausted':
                    self._state = RecoveryState.CRITICAL_LOST
                    return self._build_decision(
                        level, score, pose, ACTION_ESCALATE_CRITICAL_LOST, gate_reason, ts
                    )
                # 冷却或滑窗限流期间绝不重复发大地图请求：保持停车并继续等待/重采样
                return self._build_decision(
                    level, score, pose, ACTION_HALT_AND_RESAMPLE, gate_reason, ts
                )
            return self._build_decision(
                level, score, pose, ACTION_TRIGGER_FEATURE_RESYNC,
                f'feature_resync_attempt:{self._resync_attempts}/{cfg.feature_resync_max_attempts}', ts
            )

        if self._state == RecoveryState.MAP_CHECK_REQUESTED:
            if level == ConfidenceLevel.HIGH:
                return self._build_decision(
                    level, score, pose, ACTION_HALT_AND_RESAMPLE, 'confirming_map_check_recovery', ts
                )
            # 大地图校核已发出但仍未恢复 -> 检查是否允许重试，否则进入 CRITICAL_LOST
            allowed, gate_reason = self._can_request_map_check(ts)
            if allowed:
                self._map_check_retries += 1
                self._map_check_timestamps.append(ts)
                return self._build_decision(
                    level, score, pose, ACTION_REQUEST_SINGLE_MAP_CHECK, 'retry_single_map_check', ts
                )
            if gate_reason == 'map_check_retries_exhausted':
                self._state = RecoveryState.CRITICAL_LOST
                return self._build_decision(
                    level, score, pose, ACTION_ESCALATE_CRITICAL_LOST, 'map_check_failed_critical_lost', ts
                )
            # 冷却期内保持停车等待，严禁连按大地图
            return self._build_decision(
                level, score, pose, ACTION_HALT_AND_RESAMPLE, gate_reason, ts
            )

        self._state = RecoveryState.CRITICAL_LOST
        return self._build_decision(
            level, score, pose, ACTION_ESCALATE_CRITICAL_LOST, 'unexpected_state', ts
        )
