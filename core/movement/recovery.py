"""位移停滞检测与四级递进脱困控制器（零 OK-script 依赖，纯事件与时钟驱动，严禁阻塞 sleep）。

四级脱困递进顺序：
  1. TIER1_JUMP             : 保持前进并点按 SPACE 越过低矮台阶/石块
  2. TIER2_STRAFE           : 交替执行 W+A / W+D 侧向滑步配合小幅偏转绕开正面障碍
  3. TIER3_BACKOFF          : 短暂后退 S 脱离死角卡位
  4. TIER4_BLOCKED_ESCALATE : 在角色朝向前方生成硬阻断 DynamicObstacle，交由 P3 规划器动态绕路
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
import math
from typing import Deque, Optional, Tuple
import uuid

from core.contracts import ControlCommand, PoseEstimate, WorldCoord
from core.mapping.coords import world_distance
from core.mapping.terrain import DynamicObstacle


class UnstuckTier(str, Enum):
    """四级递进脱困等级。"""

    NONE = 'NONE'
    TIER1_JUMP = 'TIER1_JUMP'
    TIER2_STRAFE = 'TIER2_STRAFE'
    TIER3_BACKOFF = 'TIER3_BACKOFF'
    TIER4_BLOCKED_ESCALATE = 'TIER4_BLOCKED_ESCALATE'


@dataclass(frozen=True)
class RecoveryConfig:
    """卡死检测与四级脱困参数配置。"""

    stall_window_sec: float = 1.2
    min_progress_world: float = 0.6
    tier_attempt_duration_sec: float = 0.8
    max_attempts_before_block: int = 3
    obstacle_ahead_distance: float = 2.0
    obstacle_radius_world: float = 2.5
    obstacle_ttl_sec: float = 300.0
    recovery_progress_world: float = 1.0
    staged_3tier_mode: bool = False
    tier1_jump_observe_sec: float = 1.5
    tier2_backoff_sec: float = 0.35
    tier2_strafe_sec: float = 0.60
    tier3_target_cooldown_sec: float = 180.0

    def __post_init__(self) -> None:
        if self.stall_window_sec <= 0.0:
            raise ValueError(f'stall_window_sec 必须大于 0: {self.stall_window_sec}')
        if self.min_progress_world <= 0.0:
            raise ValueError(f'min_progress_world 必须大于 0: {self.min_progress_world}')
        if self.tier_attempt_duration_sec <= 0.0:
            raise ValueError(f'tier_attempt_duration_sec 必须大于 0: {self.tier_attempt_duration_sec}')
        if self.obstacle_radius_world <= 0.0:
            raise ValueError(f'obstacle_radius_world 必须大于 0: {self.obstacle_radius_world}')


@dataclass(frozen=True)
class RecoveryStepOutput:
    """单步脱困评估与覆盖指令输出。"""

    is_intervening: bool
    tier: UnstuckTier
    override_command: Optional[ControlCommand] = None
    obstacle_to_register: Optional[DynamicObstacle] = None
    request_target_reselect: bool = False
    reason: str = ''


class StuckDetector:
    """基于滑动时间窗的真实世界位移停滞检测器。

    仅在控制器持续输出移动指令且定位可信时累计样本；
    主动停车、等待传送或定位不可信时自动重置计时器，绝不误判卡死。
    """

    def __init__(self, config: Optional[RecoveryConfig] = None) -> None:
        self._config: RecoveryConfig = config or RecoveryConfig()
        self._samples: Deque[Tuple[float, WorldCoord]] = deque()

    def reset(self) -> None:
        self._samples.clear()

    def update(
        self,
        coord: Optional[WorldCoord],
        now_ts: float,
        is_commanding_movement: bool,
        is_pose_trusted: bool,
    ) -> bool:
        if not is_commanding_movement or not is_pose_trusted or coord is None:
            self.reset()
            return False

        ts = float(now_ts)
        if self._samples and self._samples[-1][1].region_id != coord.region_id:
            self.reset()

        self._samples.append((ts, coord))

        # 保留刚好覆盖 stall_window_sec 的最早样本，淘汰过旧冗余样本
        cutoff = ts - self._config.stall_window_sec
        while len(self._samples) >= 2 and self._samples[1][0] <= cutoff:
            self._samples.popleft()

        oldest_ts, oldest_coord = self._samples[0]
        if (ts - oldest_ts) < self._config.stall_window_sec:
            return False

        net_disp = world_distance(oldest_coord, coord)
        return net_disp < self._config.min_progress_world


class UnstuckRecoveryController:
    """四级递进脱困状态机控制器。"""

    def __init__(self, config: Optional[RecoveryConfig] = None) -> None:
        self._config: RecoveryConfig = config or RecoveryConfig()
        self._detector = StuckDetector(self._config)
        self._active_tier: UnstuckTier = UnstuckTier.NONE
        self._tier_elapsed_sec: float = 0.0
        self._stuck_anchor: Optional[WorldCoord] = None
        self._strafe_sign: float = 1.0
        self._attempts_count: int = 0
        self._tier_first_step: bool = True

    @property
    def config(self) -> RecoveryConfig:
        return self._config

    @property
    def active_tier(self) -> UnstuckTier:
        return self._active_tier

    def reset(self) -> None:
        """清除停滞计时器与脱困状态，将控制权平滑交还 PathFollower。"""
        self._detector.reset()
        self._active_tier = UnstuckTier.NONE
        self._tier_elapsed_sec = 0.0
        self._stuck_anchor = None
        self._attempts_count = 0
        self._tier_first_step = True

    def _build_ahead_obstacle(self, pose: PoseEstimate, now_ts: float) -> DynamicObstacle:
        assert pose.coord is not None
        heading_deg = float(pose.heading_deg if pose.heading_deg is not None else 0.0)
        rad = math.radians(heading_deg)
        # 确保障碍中心严格位于角色正前方而不吞没角色当前立足点
        safe_ahead = max(
            float(self._config.obstacle_ahead_distance),
            float(self._config.obstacle_radius_world) + 0.5,
        )
        # 对齐全局坐标系 (+x 东, +y 南, heading=0 东, +90 北)
        ox = float(pose.coord.x) + safe_ahead * math.cos(rad)
        oy = float(pose.coord.y) - safe_ahead * math.sin(rad)
        center = WorldCoord(
            region_id=pose.coord.region_id,
            x=ox,
            y=oy,
            layer=pose.coord.layer,
            coord_space=pose.coord.coord_space,
        )
        return DynamicObstacle(
            obstacle_id=f'stuck_{uuid.uuid4().hex[:8]}',
            region_id=pose.coord.region_id,
            center=center,
            radius_world=self._config.obstacle_radius_world,
            penalty_cost=0.0,
            is_hard_block=True,
            reason='unstuck_tier4_blocked',
            created_at=float(now_ts),
            expires_at=float(now_ts) + self._config.obstacle_ttl_sec,
        )

    def _command_for_tier(self, tier: UnstuckTier) -> ControlCommand:
        if self._config.staged_3tier_mode:
            if tier == UnstuckTier.TIER1_JUMP:
                # 1 级（过矮障）：保持 W，首帧点按 Space 跳跃 1 次，后续保持 W 观察 1.5s 位移
                do_jump = self._tier_first_step
                self._tier_first_step = False
                return ControlCommand(
                    move_vec=(0.0, 1.0),
                    yaw_delta_deg=0.0,
                    jump=do_jump,
                    sprint=False,
                    reason='unstuck_stage1_jump_and_observe',
                )
            if tier == UnstuckTier.TIER2_STRAFE:
                # 2 级（侧向绕障）：松开 W，先短时后退 S (0.35s)，再左/右侧移 A/D (0.6s) + 跳跃 + 轻微视角偏转
                if self._tier_elapsed_sec < self._config.tier2_backoff_sec:
                    return ControlCommand(
                        move_vec=(0.0, -1.0),
                        yaw_delta_deg=0.0,
                        jump=False,
                        sprint=False,
                        reason='unstuck_stage2_backoff',
                    )
                do_jump = self._tier_first_step
                self._tier_first_step = False
                return ControlCommand(
                    move_vec=(self._strafe_sign, 0.0),
                    yaw_delta_deg=self._strafe_sign * 12.0,
                    jump=do_jump,
                    sprint=False,
                    reason='unstuck_stage2_strafe_jump',
                )
            return ControlCommand(move_vec=(0.0, 0.0), reason='unstuck_stop')

        if tier == UnstuckTier.TIER1_JUMP:
            return ControlCommand(
                move_vec=(0.0, 1.0),
                yaw_delta_deg=0.0,
                jump=True,
                sprint=False,
                reason='unstuck_tier1_jump',
            )
        if tier == UnstuckTier.TIER2_STRAFE:
            return ControlCommand(
                move_vec=(self._strafe_sign, 1.0),
                yaw_delta_deg=self._strafe_sign * 10.0,
                jump=False,
                sprint=False,
                reason='unstuck_tier2_strafe',
            )
        if tier == UnstuckTier.TIER3_BACKOFF:
            return ControlCommand(
                move_vec=(0.0, -1.0),
                yaw_delta_deg=0.0,
                jump=False,
                sprint=False,
                reason='unstuck_tier3_backoff',
            )
        return ControlCommand(move_vec=(0.0, 0.0), reason='unstuck_stop')

    def update(
        self,
        pose: PoseEstimate,
        is_commanding_movement: bool,
        is_pose_trusted: bool,
        dt_sec: float,
        now_ts: float,
    ) -> RecoveryStepOutput:
        """评估停滞状态并在卡死时输出分级脱困覆盖指令或 Tier-4 障碍升级信号。"""
        if not is_pose_trusted or pose.coord is None:
            self.reset()
            return RecoveryStepOutput(
                is_intervening=False,
                tier=UnstuckTier.NONE,
                reason='pose_untrusted_reset',
            )

        # 未介入时由 StuckDetector 检测是否发生位移停滞
        if self._active_tier == UnstuckTier.NONE:
            stuck = self._detector.update(
                coord=pose.coord,
                now_ts=now_ts,
                is_commanding_movement=is_commanding_movement,
                is_pose_trusted=is_pose_trusted,
            )
            if not stuck:
                return RecoveryStepOutput(
                    is_intervening=False,
                    tier=UnstuckTier.NONE,
                    reason='moving_normally',
                )
            self._active_tier = UnstuckTier.TIER1_JUMP
            self._tier_elapsed_sec = 0.0
            self._stuck_anchor = pose.coord
            self._attempts_count = 1
            self._tier_first_step = True
            return RecoveryStepOutput(
                is_intervening=True,
                tier=self._active_tier,
                override_command=self._command_for_tier(self._active_tier),
                reason='stuck_detected_enter_tier1_jump',
            )

        # 介入期间：一旦检测到已脱离卡死锚点产生有效位移，立即退出干预交还控制权
        # 在 3 级脱困 Stage-2 后退 (S) 子阶段抑制早退，避免后退离开墙体即误判脱困而跳过侧移绕障
        in_stage2_backoff = (
            self._config.staged_3tier_mode
            and self._active_tier == UnstuckTier.TIER2_STRAFE
            and self._tier_elapsed_sec < self._config.tier2_backoff_sec
        )
        if (
            not in_stage2_backoff
            and self._stuck_anchor is not None
            and pose.coord.region_id == self._stuck_anchor.region_id
            and world_distance(pose.coord, self._stuck_anchor) >= self._config.recovery_progress_world
        ):
            self.reset()
            return RecoveryStepOutput(
                is_intervening=False,
                tier=UnstuckTier.NONE,
                reason='unstuck_progress_restored',
            )

        prev_elapsed = self._tier_elapsed_sec
        self._tier_elapsed_sec += max(0.0, float(dt_sec))
        if self._config.staged_3tier_mode:
            stage1_dur = float(self._config.tier1_jump_observe_sec)
            stage2_dur = float(self._config.tier2_backoff_sec + self._config.tier2_strafe_sec)
            if self._active_tier == UnstuckTier.TIER1_JUMP and self._tier_elapsed_sec >= stage1_dur:
                self._tier_elapsed_sec = 0.0
                self._active_tier = UnstuckTier.TIER2_STRAFE
                self._strafe_sign = -self._strafe_sign
                self._tier_first_step = True
                self._attempts_count += 1
            elif self._active_tier == UnstuckTier.TIER2_STRAFE:
                if prev_elapsed < self._config.tier2_backoff_sec <= self._tier_elapsed_sec:
                    # 后退子阶段结束切入侧移子阶段时重设锚点，避免沿用后退距离在侧移首帧早退
                    self._stuck_anchor = pose.coord
                if self._tier_elapsed_sec >= stage2_dur:
                    obstacle = self._build_ahead_obstacle(pose, now_ts)
                    self.reset()
                    return RecoveryStepOutput(
                        is_intervening=True,
                        tier=UnstuckTier.TIER4_BLOCKED_ESCALATE,
                        override_command=ControlCommand(
                            move_vec=(0.0, 0.0),
                            yaw_delta_deg=0.0,
                            sprint=False,
                            reason='unstuck_stage3_reselect_target',
                        ),
                        obstacle_to_register=obstacle,
                        request_target_reselect=True,
                        reason='stage3_blocked_escalate_full_reselect',
                    )
        elif self._tier_elapsed_sec >= self._config.tier_attempt_duration_sec:
            self._tier_elapsed_sec = 0.0
            if self._active_tier == UnstuckTier.TIER1_JUMP:
                self._active_tier = UnstuckTier.TIER2_STRAFE
                self._strafe_sign = -self._strafe_sign
                self._attempts_count += 1
            elif self._active_tier == UnstuckTier.TIER2_STRAFE:
                self._active_tier = UnstuckTier.TIER3_BACKOFF
                self._attempts_count += 1
            elif self._active_tier == UnstuckTier.TIER3_BACKOFF:
                obstacle = self._build_ahead_obstacle(pose, now_ts)
                self.reset()
                return RecoveryStepOutput(
                    is_intervening=True,
                    tier=UnstuckTier.TIER4_BLOCKED_ESCALATE,
                    override_command=ControlCommand(
                        move_vec=(0.0, 0.0),
                        yaw_delta_deg=0.0,
                        sprint=False,
                        reason='unstuck_tier4_blocked_escalate',
                    ),
                    obstacle_to_register=obstacle,
                    reason='tier4_blocked_escalate_register_obstacle',
                )

        return RecoveryStepOutput(
            is_intervening=True,
            tier=self._active_tier,
            override_command=self._command_for_tier(self._active_tier),
            reason=f'intervening:{self._active_tier.value}',
        )
