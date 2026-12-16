"""端到端动态采集任务调度引擎（零 OK-script、零 pynput 依赖，彻底取代固定路线脚本）。

闭环装配：
  P1 (VisionPipeline + CollectibleDetector)
  + P2 (RegionRegistry + TerrainMap + WaypointGraph + ResourceManager + NavDatabase)
  + P3 (DynamicPlanner + DynamicReplanner)
  + P4 (RealtimeNavigationController + SafeInputExecutor + SafetyGuard)
  + P5 (CollectionStateMachine[17态] + CollectionInteractor)
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Callable, Dict, Optional, Set, Tuple

import numpy as np

from core.contracts import (
    ConfidenceLevel,
    FramePacket,
    LocalizationDecision,
    PlannedPath,
    PoseEstimate,
    ResourceNode,
    TargetCandidate,
    WorldCoord,
)
from core.input_ctrl.keyboard import SafeInputExecutor
from core.movement.controller import RealtimeNavigationController
from core.planner.pipeline import DynamicPlanner
from core.planner.replanner import ReplanContext, ReplanTrigger
from core.planner.target_selector import CollectionGoal
from core.resource.manager import ResourceManager
from core.storage.db import NavDatabase
from core.task.collector import CollectionInteractor, CollectionOutcomeStatus
from core.task.state_machine import CollectionStateMachine, TaskState
from core.vision.collectible_detector import CollectibleDetector
from core.vision.pipeline import VisionPipeline

PoseProviderFn = Callable[[np.ndarray, float], Tuple[PoseEstimate, LocalizationDecision]]


def compute_assist_guidance(
    pose: Optional[PoseEstimate],
    active_target: Optional[TargetCandidate],
    active_path: Optional[PlannedPath],
) -> Tuple[Optional[float], str, Optional[float]]:
    """计算纯只读领航指引：(相对偏转角 turn_deg, 中文方向提示 turn_hint, 目标剩余距离 target_distance)。

    角度约定：+x 东=0°，-y 北=+90°，逆时针为正；turn_deg > 0 表示向左偏转，turn_deg < 0 表示向右偏转。
    """
    if pose is None or pose.coord is None or active_target is None:
        return None, '', None
    if pose.coord.region_id != active_target.coord.region_id:
        return None, f'请前往 {active_target.coord.region_id}', None

    px, py = float(pose.coord.x), float(pose.coord.y)
    tx, ty = float(active_target.coord.x), float(active_target.coord.y)
    target_dist = math.hypot(tx - px, ty - py)

    # 优先指向路径上的下一有效路点，避免绕障时直指障碍物后方
    guide_x, guide_y = tx, ty
    if active_path is not None and active_path.waypoints:
        for wp in active_path.waypoints:
            if wp.region_id == pose.coord.region_id and math.hypot(float(wp.x) - px, float(wp.y) - py) > 2.5:
                guide_x, guide_y = float(wp.x), float(wp.y)
                break

    if target_dist <= 3.0:
        return 0.0, '已抵达目标附近', round(target_dist, 2)

    if pose.heading_deg is None:
        return None, '等待朝向锁定', round(target_dist, 2)

    desired_deg = math.degrees(math.atan2(-(guide_y - py), guide_x - px))
    turn_deg = ((desired_deg - float(pose.heading_deg) + 180.0) % 360.0) - 180.0
    abs_t = abs(turn_deg)
    if abs_t <= 15.0:
        hint = '直行'
    elif abs_t >= 150.0:
        hint = '向后掉头'
    elif turn_deg > 0.0:
        hint = f'左前方 {int(round(abs_t))}°' if abs_t <= 75.0 else f'向左转 {int(round(abs_t))}°'
    else:
        hint = f'右前方 {int(round(abs_t))}°' if abs_t <= 75.0 else f'向右转 {int(round(abs_t))}°'
    return round(turn_deg, 1), hint, round(target_dist, 2)


@dataclass(frozen=True)
class TaskEngineConfig:
    """动态采集任务引擎配置。"""

    target_counts: Dict[str, int] = field(default_factory=dict)
    allowed_regions: Optional[Set[str]] = None
    max_task_duration_sec: float = 1800.0
    max_target_duration_sec: float = 120.0
    max_unfocused_sec: float = 10.0
    enable_en_route_discovery: bool = True
    discovery_ahead_world: float = 3.0
    discovery_min_confidence: float = 0.65
    discovery_merge_radius: float = 4.0
    discovery_cooldown_sec: float = 0.0
    max_lost_frames: int = 30
    max_lost_sec: float = 5.0
    assist_mode: bool = False
    assist_arrival_radius: float = 3.5


@dataclass(frozen=True)
class TaskTelemetrySnapshot:
    """单步任务状态与可观测遥测快照。"""

    state: TaskState
    collected_counts: Dict[str, int]
    target_counts: Dict[str, int]
    active_target_id: Optional[str]
    pose: Optional[PoseEstimate]
    confidence_level: ConfidenceLevel
    replan_count: int
    map_open_count: int
    recovery_count: int
    collections_succeeded: int
    collections_depleted: int
    collections_timeout: int
    discovered_nodes_count: int
    elapsed_sec: float
    exit_reason: str = ''
    assist_mode: bool = False
    turn_deg: Optional[float] = None
    turn_hint: str = ''
    target_distance: Optional[float] = None


class CollectionTaskEngine:
    """17 状态全链路动态采集任务调度引擎。"""

    def __init__(
        self,
        planner: DynamicPlanner,
        nav_controller: RealtimeNavigationController,
        collector: CollectionInteractor,
        collectible_detector: CollectibleDetector,
        resource_manager: ResourceManager,
        executor: SafeInputExecutor,
        *,
        vision_pipeline: Optional[VisionPipeline] = None,
        pose_provider: Optional[PoseProviderFn] = None,
        db: Optional[NavDatabase] = None,
        config: Optional[TaskEngineConfig] = None,
    ) -> None:
        if vision_pipeline is None and pose_provider is None:
            raise ValueError('vision_pipeline 与 pose_provider 至少需提供其一')
        self._planner: DynamicPlanner = planner
        self._nav: RealtimeNavigationController = nav_controller
        self._collector: CollectionInteractor = collector
        self._detector: CollectibleDetector = collectible_detector
        self._resource_manager: ResourceManager = resource_manager
        self._executor: SafeInputExecutor = executor
        self._vision_pipeline: Optional[VisionPipeline] = vision_pipeline
        self._pose_provider: Optional[PoseProviderFn] = pose_provider
        self._db: Optional[NavDatabase] = db or resource_manager.db
        self._config: TaskEngineConfig = config or TaskEngineConfig()

        self._fsm = CollectionStateMachine(
            on_terminal_release=(lambda: None) if self._config.assist_mode else self._executor.keyboard.release_all,
        )
        self._goal: CollectionGoal = CollectionGoal(
            target_counts=dict(self._config.target_counts),
            allowed_regions=set(self._config.allowed_regions) if self._config.allowed_regions else None,
        )
        self._active_target: Optional[TargetCandidate] = None
        self._active_path: Optional[PlannedPath] = None
        self._last_pose: Optional[PoseEstimate] = None
        self._last_nav_result: Optional[Any] = None
        self._started_at: float = 0.0
        self._target_started_at: float = 0.0
        self._unfocused_elapsed: float = 0.0
        self._frame_seq: int = 0
        self._exit_reason: str = ''

        self._pending_trigger: Optional[ReplanTrigger] = None
        self._pending_discovered_node: Optional[ResourceNode] = None
        self._recovery_count: int = 0
        self._engine_replan_count: int = 0
        self._collections_succeeded: int = 0
        self._collections_depleted: int = 0
        self._collections_timeout: int = 0
        self._discovered_nodes_count: int = 0

    @property
    def state_machine(self) -> CollectionStateMachine:
        return self._fsm

    @property
    def goal(self) -> CollectionGoal:
        return self._goal

    @property
    def last_nav_result(self) -> Optional[Any]:
        return self._last_nav_result

    def start(self, goal: Optional[CollectionGoal] = None, now_ts: float = 0.0) -> None:
        """启动动态采集任务会话，从 IDLE 进入 PRECHECK_SAFETY。"""
        if goal is not None:
            self._goal = goal
        self._fsm.reset(now_ts=now_ts)
        self._nav.reset_session()
        self._collector.reset()
        self._active_target = None
        self._active_path = None
        self._last_pose = None
        self._started_at = float(now_ts)
        self._target_started_at = float(now_ts)
        self._unfocused_elapsed = 0.0
        self._frame_seq = 0
        self._exit_reason = ''
        self._pending_trigger = None
        self._pending_discovered_node = None
        self._recovery_count = 0
        self._engine_replan_count = 0
        self._collections_succeeded = 0
        self._collections_depleted = 0
        self._collections_timeout = 0
        self._discovered_nodes_count = 0
        self._consecutive_lost_frames: int = 0
        self._consecutive_lost_sec: float = 0.0
        self._last_discovery_ts: float = -1e9
        self._seen_discovery_ids: Set[str] = set()
        self._fsm.transition_to(TaskState.PRECHECK_SAFETY, 'task_started', now_ts)

    def stop(self, reason: str = 'user_stopped', now_ts: float = 0.0) -> None:
        """受控人工停止任务并释放全部按键。"""
        if not self._config.assist_mode:
            self._executor.keyboard.release_all()
        if not self._fsm.is_terminal:
            self._exit_reason = str(reason)
            self._fsm.transition_to(TaskState.ABORTED_SAFE, reason, now_ts)

    def _snapshot(self, now_ts: float) -> TaskTelemetrySnapshot:
        conf = (
            self._last_pose.confidence_level
            if self._last_pose is not None else ConfidenceLevel.LOST
        )
        turn_deg, turn_hint, target_dist = compute_assist_guidance(
            self._last_pose,
            self._active_target,
            self._active_path,
        )
        return TaskTelemetrySnapshot(
            state=self._fsm.current_state,
            collected_counts=dict(self._goal.collected_counts),
            target_counts=dict(self._goal.target_counts),
            active_target_id=self._active_target.node_id if self._active_target else None,
            pose=self._last_pose,
            confidence_level=conf,
            replan_count=self._nav.telemetry.replan_count + self._engine_replan_count,
            map_open_count=self._nav.telemetry.map_open_count,
            recovery_count=self._recovery_count + self._nav.telemetry.unstuck_count,
            collections_succeeded=self._collections_succeeded,
            collections_depleted=self._collections_depleted,
            collections_timeout=self._collections_timeout,
            discovered_nodes_count=self._discovered_nodes_count,
            elapsed_sec=max(0.0, float(now_ts) - self._started_at),
            exit_reason=self._exit_reason,
            assist_mode=bool(self._config.assist_mode),
            turn_deg=turn_deg,
            turn_hint=turn_hint,
            target_distance=target_dist,
        )

    def _abort_safe(self, reason: str, now_ts: float) -> TaskTelemetrySnapshot:
        self._exit_reason = str(reason)
        if not self._config.assist_mode:
            self._executor.keyboard.release_all()
        if not self._fsm.is_terminal:
            self._fsm.transition_to(TaskState.ABORTED_SAFE, reason, now_ts)
        return self._snapshot(now_ts)

    def _get_pose_and_decision(
        self,
        frame_bgr: np.ndarray,
        is_foreground: bool,
        now_ts: float,
    ) -> Tuple[PoseEstimate, LocalizationDecision]:
        if self._pose_provider is not None:
            return self._pose_provider(frame_bgr, now_ts)
        assert self._vision_pipeline is not None
        self._frame_seq += 1
        h, w = frame_bgr.shape[:2]
        pkt = FramePacket(
            frame_id=self._frame_seq,
            timestamp_monotonic=float(now_ts),
            raw_bgr=frame_bgr,
            norm_bgr=frame_bgr,
            raw_size=(w, h),
            client_rect=(0, 0, w, h),
            is_foreground=is_foreground,
        )
        vres = self._vision_pipeline.process_frame(pkt)
        return vres.pose, vres.decision

    def _sync_nav_plan(self, target: TargetCandidate, path: PlannedPath, teleport_completed: bool = False) -> None:
        self._active_target = target
        self._active_path = path
        self._nav._current_target = target  # 同步协调器活动目标
        self._nav._current_path = path
        self._nav._follower.set_path(path, teleport_completed=teleport_completed)
        self._nav._recovery.reset()

    def _clear_nav_plan(self) -> None:
        self._active_target = None
        self._active_path = None
        self._nav._current_target = None
        self._nav._current_path = None
        self._nav._follower.clear_path()
        self._nav._recovery.reset()

    def _try_en_route_discovery(
        self,
        frame_bgr: np.ndarray,
        pose: PoseEstimate,
        now_ts: float,
    ) -> bool:
        """在 NAVIGATING 过程中检测前方新资源点，空间去重入库并在更优时触发抢占重规划。"""
        if not self._config.enable_en_route_discovery or pose.coord is None:
            return False
        if self._config.discovery_cooldown_sec > 0.0 and (now_ts - self._last_discovery_ts) < self._config.discovery_cooldown_sec:
            return False
        pending_mats = set(self._goal.pending_materials())
        if not pending_mats:
            return False

        det = self._detector.detect(frame_bgr)
        if (
            not det.detected
            or det.material_type is None
            or det.material_type not in pending_mats
            or det.confidence < self._config.discovery_min_confidence
        ):
            return False

        heading_deg = float(pose.heading_deg if pose.heading_deg is not None else 0.0)
        rad = math.radians(heading_deg)
        est_x = float(pose.coord.x) + self._config.discovery_ahead_world * math.cos(rad)
        est_y = float(pose.coord.y) - self._config.discovery_ahead_world * math.sin(rad)
        est_coord = WorldCoord(
            region_id=pose.coord.region_id,
            x=est_x,
            y=est_y,
            layer=pose.coord.layer,
            coord_space=pose.coord.coord_space,
        )
        disc_node = self._resource_manager.report_discovered_node(
            material_type=det.material_type,
            coord=est_coord,
            confidence=det.confidence,
            merge_radius=self._config.discovery_merge_radius,
            expected_yield=1,
            source='en_route_vision',
            now_ts=now_ts,
        )
        self._last_discovery_ts = float(now_ts)
        if self._active_target is not None and disc_node.node_id == self._active_target.node_id:
            return False
        if disc_node.node_id in self._seen_discovery_ids:
            return False
        self._seen_discovery_ids.add(disc_node.node_id)

        self._discovered_nodes_count += 1
        rctx = ReplanContext(
            player_coord=pose.coord,
            region_id=pose.coord.region_id,
            goal=self._goal,
            current_target=self._active_target,
            current_path=self._active_path,
            now_ts=now_ts,
        )
        rdec = self._planner.replanner.evaluate_trigger(
            rctx,
            trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
            discovered_node=disc_node,
        )
        if rdec.should_replan:
            self._pending_trigger = ReplanTrigger.NEW_RESOURCE_DISCOVERED
            self._pending_discovered_node = disc_node
            return True
        return False

    def step(
        self,
        frame_bgr: np.ndarray,
        is_foreground: bool,
        dt_sec: float,
        now_ts: float,
    ) -> TaskTelemetrySnapshot:
        """执行 17 状态采集任务引擎单步闭环驱动。"""
        # 本帧可能提前返回，不能沿用前一帧的运动指令。
        self._last_nav_result = None
        ts = float(now_ts)
        if self._fsm.current_state == TaskState.IDLE or self._fsm.is_terminal:
            return self._snapshot(ts)

        # 1. 最高优先级安全与超时拦截
        if self._executor.safety_guard.poll_once() or self._executor.safety_guard.is_stopped:
            reason = f'estop:{self._executor.safety_guard.stop_reason or "stopped"}'
            return self._abort_safe(reason, ts)

        if not is_foreground:
            if not self._config.assist_mode:
                self._executor.keyboard.release_all()
            self._unfocused_elapsed += max(0.0, float(dt_sec))
            if self._unfocused_elapsed >= self._config.max_unfocused_sec:
                return self._abort_safe('window_unfocused_timeout', ts)
            return self._snapshot(ts)
        self._unfocused_elapsed = 0.0

        if (ts - self._started_at) >= self._config.max_task_duration_sec:
            return self._abort_safe('task_max_duration_exceeded', ts)

        # 2. 获取实时位姿与定位置信度决策
        pose, decision = self._get_pose_and_decision(frame_bgr, is_foreground, ts)
        self._last_pose = pose
        if pose.coord is not None and decision.is_pose_trusted:
            self._consecutive_lost_frames = 0
            self._consecutive_lost_sec = 0.0
        state = self._fsm.current_state

        # 3. 17 状态分派处理
        if state == TaskState.PRECHECK_SAFETY:
            self._fsm.transition_to(TaskState.LOCALIZING, 'safety_precheck_passed', ts)
            return self._snapshot(ts)

        if state == TaskState.LOCALIZING:
            if decision.is_pose_trusted and pose.coord is not None:
                self._fsm.transition_to(TaskState.EVALUATING_QUOTA, 'initial_pose_locked', ts)
            else:
                self._recovery_count += 1
                self._fsm.transition_to(TaskState.RECOVERING_LOCALIZATION, 'initial_pose_untrusted', ts)
            return self._snapshot(ts)

        if state == TaskState.RECOVERING_LOCALIZATION:
            if not self._config.assist_mode:
                self._nav.step(pose, decision, self._goal, is_foreground=is_foreground, dt_sec=dt_sec, now_ts=ts)
            if decision.is_pose_trusted and pose.coord is not None and not decision.should_halt_movement:
                self._consecutive_lost_frames = 0
                self._consecutive_lost_sec = 0.0
                if self._pending_trigger is not None:
                    next_s = TaskState.REPLANNING
                elif self._active_target is not None:
                    next_s = TaskState.NAVIGATING
                else:
                    next_s = TaskState.EVALUATING_QUOTA
                self._fsm.transition_to(next_s, 'localization_restored', ts)
            else:
                self._consecutive_lost_frames += 1
                self._consecutive_lost_sec += max(0.0, float(dt_sec))
                if (
                    self._consecutive_lost_frames >= max(1, int(self._config.max_lost_frames))
                    and self._consecutive_lost_sec >= float(self._config.max_lost_sec)
                ):
                    return self._abort_safe('localization_lost_timeout', ts)
            return self._snapshot(ts)

        if state == TaskState.EVALUATING_QUOTA:
            if self._goal.is_completed():
                self._exit_reason = 'goal_completed'
                self._fsm.transition_to(TaskState.COMPLETED, 'all_quotas_satisfied', ts)
            else:
                self._fsm.transition_to(TaskState.PLANNING_TARGET, 'quota_remaining', ts)
            return self._snapshot(ts)

        if state == TaskState.PLANNING_TARGET:
            if pose.coord is None:
                self._consecutive_lost_frames += 1
                self._consecutive_lost_sec += max(0.0, float(dt_sec))
                self._recovery_count += 1
                self._fsm.transition_to(TaskState.RECOVERING_LOCALIZATION, 'planning_pose_missing_recover', ts)
                return self._snapshot(ts)
            plan_res = self._planner.plan_next(pose.coord, self._goal, now_ts=ts)
            if plan_res.goal_completed:
                self._exit_reason = 'goal_completed'
                self._fsm.transition_to(TaskState.COMPLETED, 'all_quotas_satisfied', ts)
                return self._snapshot(ts)
            if not plan_res.has_plan or plan_res.selected_target is None or plan_res.planned_path is None:
                return self._abort_safe('NO_REACHABLE_TARGETS', ts)

            self._target_started_at = ts
            self._sync_nav_plan(plan_res.selected_target, plan_res.planned_path, teleport_completed=False)
            if plan_res.planned_path.via_teleport_id and not self._config.assist_mode:
                self._fsm.transition_to(TaskState.PREPARING_TELEPORT, 'teleport_route_selected', ts)
            else:
                self._fsm.transition_to(TaskState.NAVIGATING, 'walk_route_selected', ts)
            return self._snapshot(ts)

        if state == TaskState.PREPARING_TELEPORT:
            if not self._config.assist_mode:
                self._executor.keyboard.release_all()
            self._fsm.transition_to(TaskState.EXECUTING_TELEPORT, 'teleport_ready', ts)
            return self._snapshot(ts)

        if state == TaskState.EXECUTING_TELEPORT:
            if not self._config.assist_mode:
                self._nav.step(pose, decision, self._goal, is_foreground=is_foreground, dt_sec=dt_sec, now_ts=ts)
            self._fsm.transition_to(TaskState.NAVIGATING, 'teleport_executed', ts)
            return self._snapshot(ts)

        if state == TaskState.NAVIGATING:
            if decision.should_halt_movement or not decision.is_pose_trusted or pose.coord is None:
                if not self._config.assist_mode:
                    self._executor.keyboard.release_all()
                self._recovery_count += 1
                self._fsm.transition_to(TaskState.RECOVERING_LOCALIZATION, 'nav_localization_lost', ts)
                return self._snapshot(ts)

            if (ts - self._target_started_at) >= self._config.max_target_duration_sec:
                self._pending_trigger = ReplanTrigger.TARGET_UNAVAILABLE
                self._fsm.transition_to(TaskState.REPLANNING, 'single_target_timeout', ts)
                return self._snapshot(ts)

            # 沿途动态发现未入库资源点并在更优时抢占重规划（纯只读领航模式下禁用自动发现抢占，专注既定采集点）
            if not self._config.assist_mode and self._try_en_route_discovery(frame_bgr, pose, ts):
                self._fsm.transition_to(TaskState.REPLANNING, 'en_route_resource_discovered', ts)
                return self._snapshot(ts)

            if self._config.assist_mode:
                if self._active_target is None:
                    self._fsm.transition_to(TaskState.REPLANNING, 'assist_missing_target', ts)
                    return self._snapshot(ts)
                dist = math.hypot(
                    float(pose.coord.x) - float(self._active_target.coord.x),
                    float(pose.coord.y) - float(self._active_target.coord.y),
                )
                if (
                    pose.coord.region_id == self._active_target.coord.region_id
                    and dist <= float(self._config.assist_arrival_radius)
                ):
                    self._fsm.transition_to(TaskState.APPROACHING_COLLECTIBLE, 'assist_arrived_at_target', ts)
                return self._snapshot(ts)

            nav_res = self._nav.step(pose, decision, self._goal, is_foreground=is_foreground, dt_sec=dt_sec, now_ts=ts)
            self._last_nav_result = nav_res
            if nav_res.status == 'ARRIVED':
                self._fsm.transition_to(TaskState.APPROACHING_COLLECTIBLE, 'arrived_at_target', ts)
            elif nav_res.status == 'UNSTUCK_INTERVENING':
                self._fsm.transition_to(TaskState.RECOVERING_STUCK, nav_res.reason, ts)
            elif nav_res.status == 'REPLANNED':
                prev_tid = self._active_target.node_id if self._active_target is not None else None
                if nav_res.active_target is not None and nav_res.active_path is not None:
                    self._active_target = nav_res.active_target
                    self._active_path = nav_res.active_path
                    if nav_res.active_target.node_id != prev_tid:
                        self._target_started_at = ts
                self._fsm.transition_to(TaskState.REPLANNING, nav_res.reason, ts)
            elif nav_res.status in ('HALTED_LOW_CONFIDENCE', 'MAP_CHECK_TRIGGERED'):
                self._recovery_count += 1
                self._fsm.transition_to(TaskState.RECOVERING_LOCALIZATION, nav_res.reason, ts)
            elif nav_res.status == 'NO_PLAN':
                return self._abort_safe('NO_REACHABLE_TARGETS', ts)
            return self._snapshot(ts)

        if state == TaskState.RECOVERING_STUCK:
            if (ts - self._target_started_at) >= self._config.max_target_duration_sec:
                if not self._config.assist_mode:
                    self._executor.keyboard.release_all()
                self._nav._recovery.reset()
                self._pending_trigger = ReplanTrigger.TARGET_UNAVAILABLE
                self._fsm.transition_to(TaskState.REPLANNING, 'single_target_timeout_in_recovery', ts)
                return self._snapshot(ts)

            nav_res = self._nav.step(pose, decision, self._goal, is_foreground=is_foreground, dt_sec=dt_sec, now_ts=ts)
            self._last_nav_result = nav_res
            if nav_res.status == 'ARRIVED':
                self._fsm.transition_to(TaskState.APPROACHING_COLLECTIBLE, 'arrived_during_stuck_recovery', ts)
            elif nav_res.status == 'NAVIGATING':
                self._fsm.transition_to(TaskState.NAVIGATING, 'unstuck_recovered', ts)
            elif nav_res.status == 'REPLANNED':
                prev_tid = self._active_target.node_id if self._active_target is not None else None
                if nav_res.active_target is not None and nav_res.active_path is not None:
                    self._active_target = nav_res.active_target
                    self._active_path = nav_res.active_path
                    if nav_res.active_target.node_id != prev_tid:
                        self._target_started_at = ts
                self._fsm.transition_to(TaskState.REPLANNING, nav_res.reason, ts)
            elif nav_res.status in ('HALTED_LOW_CONFIDENCE', 'MAP_CHECK_TRIGGERED'):
                self._recovery_count += 1
                self._fsm.transition_to(TaskState.RECOVERING_LOCALIZATION, nav_res.reason, ts)
            elif nav_res.status == 'NO_PLAN':
                return self._abort_safe('NO_REACHABLE_TARGETS', ts)
            return self._snapshot(ts)

        if state == TaskState.REPLANNING:
            if pose.coord is None:
                self._consecutive_lost_frames += 1
                self._consecutive_lost_sec += max(0.0, float(dt_sec))
                self._recovery_count += 1
                if (
                    self._consecutive_lost_frames >= max(1, int(self._config.max_lost_frames))
                    and self._consecutive_lost_sec >= float(self._config.max_lost_sec)
                ):
                    return self._abort_safe('localization_lost_timeout', ts)
                self._fsm.transition_to(TaskState.RECOVERING_LOCALIZATION, 'replan_pose_missing_recover', ts)
                return self._snapshot(ts)
            if self._pending_trigger is not None:
                trig = self._pending_trigger
                disc = self._pending_discovered_node
                self._pending_trigger = None
                self._pending_discovered_node = None
                plan_res = self._planner.plan_next(
                    pose.coord,
                    self._goal,
                    current_target=self._active_target,
                    current_path=self._active_path,
                    trigger=trig,
                    discovered_node=disc,
                    now_ts=ts,
                )
                self._engine_replan_count += 1
                if plan_res.goal_completed:
                    self._exit_reason = 'goal_completed'
                    self._fsm.transition_to(TaskState.COMPLETED, 'all_quotas_satisfied', ts)
                    return self._snapshot(ts)
                if not plan_res.has_plan or plan_res.selected_target is None or plan_res.planned_path is None:
                    return self._abort_safe('NO_REACHABLE_TARGETS', ts)
                self._target_started_at = ts
                self._sync_nav_plan(plan_res.selected_target, plan_res.planned_path, teleport_completed=False)
                if plan_res.planned_path.via_teleport_id and not self._config.assist_mode:
                    self._fsm.transition_to(TaskState.PREPARING_TELEPORT, 'replanned_teleport', ts)
                else:
                    self._fsm.transition_to(TaskState.NAVIGATING, 'replanned_walk', ts)
                return self._snapshot(ts)

            # 已在 nav_controller 内完成局部重算时直接返回 NAVIGATING
            if self._active_target is not None and self._active_path is not None:
                self._fsm.transition_to(TaskState.NAVIGATING, 'resume_after_replan', ts)
            else:
                self._fsm.transition_to(TaskState.EVALUATING_QUOTA, 'reevaluate_after_replan', ts)
            return self._snapshot(ts)

        if state == TaskState.APPROACHING_COLLECTIBLE:
            if not self._config.assist_mode:
                self._executor.keyboard.release_all()
            self._collector.reset()
            self._fsm.transition_to(TaskState.VERIFYING_PRESENCE, 'stationary_ready_to_verify', ts)
            return self._snapshot(ts)

        if state in (
            TaskState.VERIFYING_PRESENCE,
            TaskState.INTERACTING_COLLECT,
            TaskState.CONFIRMING_COLLECTION,
        ):
            if self._active_target is None:
                self._fsm.transition_to(TaskState.REPLANNING, 'missing_active_target', ts)
                return self._snapshot(ts)
            dist_to_target: Optional[float] = None
            if pose.coord is not None and pose.coord.region_id == self._active_target.coord.region_id:
                dist_to_target = math.hypot(
                    float(pose.coord.x) - float(self._active_target.coord.x),
                    float(pose.coord.y) - float(self._active_target.coord.y),
                )
            c_res = self._collector.step(
                node_id=self._active_target.node_id,
                material_type=self._active_target.material_type,
                frame_bgr=frame_bgr,
                expected_yield=self._active_target.expected_yield,
                is_foreground=is_foreground,
                should_halt_movement=decision.should_halt_movement,
                now_ts=ts,
                distance_to_target=dist_to_target,
                assist_mode=bool(self._config.assist_mode),
            )
            if c_res.status == CollectionOutcomeStatus.HALTED_BY_SAFETY:
                if self._executor.safety_guard.is_stopped:
                    return self._abort_safe(c_res.message, ts)
                self._recovery_count += 1
                self._fsm.transition_to(TaskState.RECOVERING_LOCALIZATION, c_res.message, ts)
            elif c_res.status == CollectionOutcomeStatus.INTERACTION_RETRYING:
                if c_res.attempt_count >= 1:
                    if state == TaskState.VERIFYING_PRESENCE:
                        self._fsm.transition_to(TaskState.INTERACTING_COLLECT, c_res.message, ts)
                    elif state == TaskState.INTERACTING_COLLECT:
                        self._fsm.transition_to(TaskState.CONFIRMING_COLLECTION, c_res.message, ts)
            elif c_res.status == CollectionOutcomeStatus.SUCCESS:
                if state == TaskState.VERIFYING_PRESENCE:
                    self._fsm.transition_to(TaskState.INTERACTING_COLLECT, 'contact_pickup_absorb', ts)
                    self._fsm.transition_to(TaskState.CONFIRMING_COLLECTION, 'confirming_pickup', ts)
                elif state == TaskState.INTERACTING_COLLECT:
                    self._fsm.transition_to(TaskState.CONFIRMING_COLLECTION, 'confirming_pickup', ts)
                self._collections_succeeded += 1
                mat = self._active_target.material_type
                self._goal.collected_counts[mat] = self._goal.collected_counts.get(mat, 0) + c_res.actual_yield
                self._clear_nav_plan()
                self._fsm.transition_to(TaskState.EVALUATING_QUOTA, 'collection_confirmed', ts)
            elif c_res.status in (
                CollectionOutcomeStatus.UNAVAILABLE_DEPLETED,
                CollectionOutcomeStatus.INTERACTION_TIMEOUT,
            ):
                if c_res.status == CollectionOutcomeStatus.UNAVAILABLE_DEPLETED:
                    self._collections_depleted += 1
                else:
                    self._collections_timeout += 1
                self._pending_trigger = ReplanTrigger.TARGET_UNAVAILABLE
                self._fsm.transition_to(TaskState.REPLANNING, c_res.status.value, ts)
            return self._snapshot(ts)

        return self._snapshot(ts)
