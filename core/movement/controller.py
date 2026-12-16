"""实时闭环导航总协调器（零 OK-script、零 pynput 依赖，严禁阻塞盲走）。

串联链路：
  Vision (PoseEstimate + LocalizationDecision)
    -> Safety & Confidence Gate (SafeInputExecutor + 严格限流单次开图校核)
    -> DynamicPlanner (L1 目标选择 + L2 加权 A* + 7 类事件重规划)
    -> PathFollower (PID 闭环航向与路径跟随 + 偏航 CTE 检测)
    -> UnstuckRecoveryController (四级递进脱困 + Tier-4 障碍注入重规划)
    -> SafeInputExecutor (ScanCode 键鼠输出与防粘滞全释放)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from core.contracts import (
    ConfidenceLevel,
    ControlCommand,
    LocalizationDecision,
    PlannedPath,
    PoseEstimate,
    ResourceNode,
    TargetCandidate,
)
from core.input_ctrl.keyboard import SafeInputExecutor
from core.movement.follower import FollowStepResult, PathFollower
from core.movement.recovery import (
    RecoveryStepOutput,
    UnstuckRecoveryController,
    UnstuckTier,
)
from core.planner.pipeline import DynamicPlanner
from core.planner.replanner import ReplanTrigger
from core.planner.target_selector import CollectionGoal
from core.storage.db import NavDatabase


@dataclass(frozen=True)
class NavControllerConfig:
    """实时导航总协调器频控与调度配置。"""

    map_check_cooldown_sec: float = 15.0
    max_map_opens_per_task: int = 8
    map_key: str = 'M'
    auto_confirm_teleport: bool = True
    enable_map_check_tap: bool = True
    enable_teleport_map_tap: bool = True


@dataclass
class NavigationTelemetry:
    """导航全链路运行遥测计数器。"""

    ticks: int = 0
    replan_count: int = 0
    map_open_count: int = 0
    unstuck_count: int = 0
    arrived_count: int = 0


@dataclass(frozen=True)
class NavigationTickResult:
    """单步实时闭环导航协调输出。"""

    status: str                                          # NAVIGATING | ARRIVED | GOAL_COMPLETED | HALTED_SAFETY | HALTED_LOW_CONFIDENCE | MAP_CHECK_TRIGGERED | TELEPORT_DISPATCHED | UNSTUCK_INTERVENING | REPLANNED | NO_PLAN
    command: ControlCommand
    active_target: Optional[TargetCandidate] = None
    active_path: Optional[PlannedPath] = None
    follow_result: Optional[FollowStepResult] = None
    recovery_output: Optional[RecoveryStepOutput] = None
    replan_triggered: bool = False
    map_opened: bool = False
    reason: str = ''


class RealtimeNavigationController:
    """串联视觉位姿、双层动态规划、PID 跟随、四级脱困与安全输入的实时导航中枢。"""

    def __init__(
        self,
        planner: DynamicPlanner,
        follower: PathFollower,
        recovery: UnstuckRecoveryController,
        executor: SafeInputExecutor,
        db: Optional[NavDatabase] = None,
        config: Optional[NavControllerConfig] = None,
    ) -> None:
        self._planner: DynamicPlanner = planner
        self._follower: PathFollower = follower
        self._recovery: UnstuckRecoveryController = recovery
        self._executor: SafeInputExecutor = executor
        self._db: Optional[NavDatabase] = db
        self._config: NavControllerConfig = config or NavControllerConfig()
        self._telemetry = NavigationTelemetry()

        self._current_target: Optional[TargetCandidate] = None
        self._current_path: Optional[PlannedPath] = None
        self._last_replan_ts: float = 0.0
        self._last_map_open_ts: float = -1e9

    @property
    def telemetry(self) -> NavigationTelemetry:
        return self._telemetry

    @property
    def active_target(self) -> Optional[TargetCandidate]:
        return self._current_target

    @property
    def active_path(self) -> Optional[PlannedPath]:
        return self._current_path

    def reset_session(self) -> None:
        self._executor.keyboard.release_all()
        self._follower.clear_path()
        self._recovery.reset()
        self._current_target = None
        self._current_path = None
        self._last_replan_ts = 0.0
        self._last_map_open_ts = -1e9
        self._telemetry = NavigationTelemetry()

    @staticmethod
    def _stop_cmd(reason: str) -> ControlCommand:
        return ControlCommand(move_vec=(0.0, 0.0), yaw_delta_deg=0.0, sprint=False, reason=reason)

    def _can_open_map(self, now_ts: float, is_foreground: bool) -> bool:
        if not is_foreground or self._executor.safety_guard.is_stopped:
            return False
        if self._telemetry.map_open_count >= self._config.max_map_opens_per_task:
            return False
        if (float(now_ts) - self._last_map_open_ts) < self._config.map_check_cooldown_sec:
            return False
        return True

    def _trigger_controlled_map_open(self, now_ts: float) -> None:
        self._executor.keyboard.release_all()
        self._executor.keyboard.tap_key(self._config.map_key, hold_sec=0.04)
        self._telemetry.map_open_count += 1
        self._last_map_open_ts = float(now_ts)

    def step(
        self,
        pose: PoseEstimate,
        decision: Optional[LocalizationDecision],
        goal: CollectionGoal,
        *,
        is_foreground: bool = True,
        dt_sec: float = 0.05,
        now_ts: float = 0.0,
        trigger: Optional[ReplanTrigger] = None,
        discovered_node: Optional[ResourceNode] = None,
    ) -> NavigationTickResult:
        """执行单帧实时闭环导航调度。"""
        self._telemetry.ticks += 1
        ts = float(now_ts)
        halt_from_decision = bool(
            decision is not None and (decision.should_halt_movement or not decision.is_pose_trusted)
        )
        low_pose = (
            pose.confidence_level in (ConfidenceLevel.LOW, ConfidenceLevel.LOST)
            or pose.coord is None
            or pose.heading_deg is None
        )
        should_halt = halt_from_decision or low_pose

        # 1. 第一优先级安全与定位置信度门控
        allowed, guard_reason = self._executor.enforce_guard(
            is_foreground=is_foreground,
            should_halt_movement=should_halt,
        )
        if not allowed:
            self._follower.pid.reset()
            self._recovery.reset()
            if guard_reason.startswith('estop:') or guard_reason == 'window_not_foreground':
                return NavigationTickResult(
                    status='HALTED_SAFETY',
                    command=self._stop_cmd(guard_reason),
                    active_target=self._current_target,
                    active_path=self._current_path,
                    reason=guard_reason,
                )

            # 低置信度停车期间，仅在显式允许且通过冷却/上限校验时单次按 M
            if (
                self._config.enable_map_check_tap
                and decision is not None
                and decision.recommended_action == 'REQUEST_SINGLE_MAP_CHECK'
                and self._can_open_map(ts, is_foreground=is_foreground)
            ):
                self._trigger_controlled_map_open(ts)
                return NavigationTickResult(
                    status='MAP_CHECK_TRIGGERED',
                    command=self._stop_cmd('single_map_check'),
                    active_target=self._current_target,
                    active_path=self._current_path,
                    map_opened=True,
                    reason='single_map_check_dispatched',
                )

            return NavigationTickResult(
                status='HALTED_LOW_CONFIDENCE',
                command=self._stop_cmd(guard_reason),
                active_target=self._current_target,
                active_path=self._current_path,
                reason=guard_reason,
            )

        assert pose.coord is not None and pose.heading_deg is not None

        # 2. 目标配额完成检测
        if goal.is_completed():
            self._executor.keyboard.release_all()
            self._follower.clear_path()
            self._recovery.reset()
            return NavigationTickResult(
                status='GOAL_COMPLETED',
                command=self._stop_cmd('goal_completed'),
                reason='goal_completed',
            )

        replan_triggered = False

        # 3. 初始规划或显式事件触发重规划
        if self._current_target is None or self._current_path is None or trigger is not None:
            plan_res = self._planner.plan_next(
                pose.coord,
                goal,
                current_target=self._current_target,
                current_path=self._current_path,
                trigger=trigger,
                discovered_node=discovered_node,
                now_ts=ts,
                last_replan_ts=self._last_replan_ts,
            )
            if plan_res.goal_completed:
                self._executor.keyboard.release_all()
                return NavigationTickResult(
                    status='GOAL_COMPLETED',
                    command=self._stop_cmd('goal_completed'),
                    reason='goal_completed',
                )
            if not plan_res.has_plan or plan_res.selected_target is None or plan_res.planned_path is None:
                self._executor.keyboard.release_all()
                self._follower.clear_path()
                self._recovery.reset()
                return NavigationTickResult(
                    status='NO_PLAN',
                    command=self._stop_cmd('no_reachable_target'),
                    reason=plan_res.replan_decision.reason or 'no_plan',
                )

            plan_changed = (
                self._current_path is None
                or plan_res.planned_path.plan_id != self._current_path.plan_id
            )
            if plan_changed:
                self._current_target = plan_res.selected_target
                self._current_path = plan_res.planned_path
                self._follower.set_path(self._current_path)
                self._recovery.reset()
                if plan_res.replan_decision.trigger is not None:
                    self._telemetry.replan_count += 1
                    self._last_replan_ts = ts
                    replan_triggered = True

        # 4. 闭环路径跟随
        f_res = self._follower.step(pose, decision=decision, dt_sec=dt_sec)

        if f_res.status == 'ARRIVED':
            self._executor.keyboard.release_all()
            self._recovery.reset()
            self._telemetry.arrived_count += 1
            return NavigationTickResult(
                status='ARRIVED',
                command=f_res.command,
                active_target=self._current_target,
                active_path=self._current_path,
                follow_result=f_res,
                reason='arrived_at_target',
            )

        if f_res.status == 'TELEPORT_REQUIRED':
            self._executor.keyboard.release_all()
            self._recovery.reset()
            opened = False
            if self._config.enable_teleport_map_tap and self._can_open_map(ts, is_foreground=is_foreground):
                self._trigger_controlled_map_open(ts)
                opened = True
            if self._config.auto_confirm_teleport:
                self._follower.confirm_teleport_completed()
            return NavigationTickResult(
                status='TELEPORT_DISPATCHED',
                command=f_res.command,
                active_target=self._current_target,
                active_path=self._current_path,
                follow_result=f_res,
                map_opened=opened,
                reason=f_res.command.reason,
            )

        # 偏航超限 -> 触发 P3 OFF_ROUTE 路径重算（PATH_ONLY）；冷却拦截时绝不刷新 _last_replan_ts 或重置跟随器
        if f_res.status == 'OFF_ROUTE':
            off_res = self._planner.plan_next(
                pose.coord,
                goal,
                current_target=self._current_target,
                current_path=self._current_path,
                trigger=ReplanTrigger.OFF_ROUTE,
                now_ts=ts,
                last_replan_ts=self._last_replan_ts,
            )
            if not off_res.replan_decision.should_replan:
                # 冷却期内保持当前航线与冷却计时器，等待冷却到期后再重规划
                pass
            elif (
                off_res.has_plan
                and off_res.selected_target is not None
                and off_res.planned_path is not None
                and (
                    self._current_path is None
                    or off_res.planned_path.plan_id != self._current_path.plan_id
                )
            ):
                self._current_target = off_res.selected_target
                self._current_path = off_res.planned_path
                self._follower.set_path(self._current_path, teleport_completed=True)
                self._recovery.reset()
                self._telemetry.replan_count += 1
                self._last_replan_ts = ts
                replan_triggered = True
                f_res = self._follower.step(pose, decision=decision, dt_sec=dt_sec)
            elif not off_res.has_plan or off_res.selected_target is None or off_res.planned_path is None:
                self._executor.keyboard.release_all()
                return NavigationTickResult(
                    status='NO_PLAN',
                    command=self._stop_cmd('off_route_replan_failed'),
                    follow_result=f_res,
                    reason='off_route_replan_failed',
                )

        # 5. 位移停滞检测与四级递进脱困
        is_cmd_moving = (
            abs(float(f_res.command.move_vec[0])) > 0.1
            or abs(float(f_res.command.move_vec[1])) > 0.1
        )
        is_trusted = (
            decision.is_pose_trusted
            if decision is not None else pose.confidence_level not in (ConfidenceLevel.LOW, ConfidenceLevel.LOST)
        )
        rec_out = self._recovery.update(
            pose=pose,
            is_commanding_movement=is_cmd_moving,
            is_pose_trusted=is_trusted,
            dt_sec=dt_sec,
            now_ts=ts,
        )

        # Tier-4 / 3级 升级：在前方注册硬阻断 DynamicObstacle；若请求换点则施加目标冷却并触发 FULL_TARGET_RESELECT
        if rec_out.tier == UnstuckTier.TIER4_BLOCKED_ESCALATE and rec_out.obstacle_to_register is not None:
            self._telemetry.unstuck_count += 1
            replan_trig = ReplanTrigger.PATH_BLOCKED
            unavail_reason = 'target_unavailable'
            if rec_out.request_target_reselect and self._current_target is not None:
                # 对卡死目标施加临时冷却，通知规划器执行 FULL_TARGET_RESELECT 避开死磕障碍
                rm = self._planner.resource_manager
                target_id = self._current_target.node_id
                if rm is not None and rm.get_node(target_id) is not None:
                    rm.mark_unavailable(
                        target_id,
                        reason='stuck_stage3_temp_cooldown',
                        now_ts=ts,
                        retry_after_sec=float(self._recovery.config.tier3_target_cooldown_sec),
                    )
                replan_trig = ReplanTrigger.TARGET_UNAVAILABLE
                unavail_reason = 'stuck_stage3_temp_cooldown'
            blk_res = self._planner.plan_next(
                pose.coord,
                goal,
                current_target=self._current_target,
                current_path=self._current_path,
                trigger=replan_trig,
                new_obstacle=rec_out.obstacle_to_register,
                unavailable_reason=unavail_reason,
                now_ts=ts,
                last_replan_ts=self._last_replan_ts,
            )
            self._telemetry.replan_count += 1
            self._last_replan_ts = ts
            if blk_res.has_plan and blk_res.selected_target is not None and blk_res.planned_path is not None:
                self._current_target = blk_res.selected_target
                self._current_path = blk_res.planned_path
                self._follower.set_path(self._current_path, teleport_completed=True)
                stop_cmd = self._stop_cmd('tier4_replanned')
                self._executor.execute_command(stop_cmd, is_foreground=is_foreground, should_halt_movement=False)
                return NavigationTickResult(
                    status='REPLANNED',
                    command=stop_cmd,
                    active_target=self._current_target,
                    active_path=self._current_path,
                    follow_result=f_res,
                    recovery_output=rec_out,
                    replan_triggered=True,
                    reason='tier4_obstacle_registered_and_replanned',
                )
            self._executor.keyboard.release_all()
            return NavigationTickResult(
                status='NO_PLAN',
                command=self._stop_cmd('tier4_no_detour'),
                follow_result=f_res,
                recovery_output=rec_out,
                replan_triggered=True,
                reason='tier4_no_detour_found',
            )

        # Tier 1–3 脱困干预：覆盖输出脱困指令
        if rec_out.is_intervening and rec_out.override_command is not None:
            if rec_out.reason == 'stuck_detected_enter_tier1_jump':
                self._telemetry.unstuck_count += 1
            self._executor.execute_command(
                rec_out.override_command,
                is_foreground=is_foreground,
                should_halt_movement=False,
            )
            return NavigationTickResult(
                status='UNSTUCK_INTERVENING',
                command=rec_out.override_command,
                active_target=self._current_target,
                active_path=self._current_path,
                follow_result=f_res,
                recovery_output=rec_out,
                replan_triggered=replan_triggered,
                reason=rec_out.reason,
            )

        # 6. 正常闭环控制输出
        self._executor.execute_command(
            f_res.command,
            is_foreground=is_foreground,
            should_halt_movement=False,
        )
        return NavigationTickResult(
            status='REPLANNED' if replan_triggered else 'NAVIGATING',
            command=f_res.command,
            active_target=self._current_target,
            active_path=self._current_path,
            follow_result=f_res,
            recovery_output=rec_out,
            replan_triggered=replan_triggered,
            reason=f_res.command.reason,
        )
