"""闭环路径跟随器（完全由实时 PoseEstimate 驱动，零固定按键时长盲走、零 OK-script 依赖）。

角度与坐标系方向约定（与 core/movement/pid.py、core/vision/heading.py、core/mapping/coords.py 严格一致）：
  - WorldCoord: +x 向东（右），+y 向南（下），-y 向北（上）。
  - PoseEstimate.heading_deg ∈ [-180.0, 180.0)：正东=0°，正北=+90°，逆时针为正。
  - 目标方位角公式：
      target_heading_deg = normalize_angle_deg(degrees(atan2(-(ty - y), tx - x)))
  - ControlCommand.yaw_delta_deg：
      默认 yaw_output_sign = +1.0（与 heading_deg 同号：正值逆时针左转、负值顺时针右转）；
      若直接连接右正鼠标水平像素位移，可将 FollowerConfig.yaw_output_sign 设为 -1.0。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional, Tuple

from core.contracts import (
    ConfidenceLevel,
    ControlCommand,
    LocalizationDecision,
    PlannedPath,
    PoseEstimate,
    WorldCoord,
)
from core.mapping.coords import world_distance
from core.movement.pid import (
    HeadingPIDController,
    PIDConfig,
    bearing_to_target_deg,
    shortest_angular_error_deg,
)


def _point_to_segment_dist(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    vx = bx - ax
    vy = by - ay
    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * vx + (py - ay) * vy) / seg_len_sq
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


@dataclass(frozen=True)
class FollowerConfig:
    """闭环路径跟随器参数配置。"""

    intermediate_arrival_radius: float = 1.8
    final_arrival_radius: float = 1.0
    off_route_threshold_world: float = 6.0
    turn_in_place_threshold_deg: float = 65.0
    sprint_max_heading_error_deg: float = 18.0
    slowdown_distance_world: float = 4.0
    corner_slowdown_angle_deg: float = 35.0
    yaw_output_sign: float = 1.0

    def __post_init__(self) -> None:
        if self.intermediate_arrival_radius <= 0.0 or self.final_arrival_radius <= 0.0:
            raise ValueError('到达半径必须大于 0')
        if self.off_route_threshold_world <= 0.0:
            raise ValueError('off_route_threshold_world 必须大于 0')
        if self.turn_in_place_threshold_deg <= 0.0:
            raise ValueError('turn_in_place_threshold_deg 必须大于 0')
        if self.yaw_output_sign not in (1.0, -1.0):
            raise ValueError(f'yaw_output_sign 必须为 +1.0 或 -1.0: {self.yaw_output_sign}')


@dataclass(frozen=True)
class FollowStepResult:
    """PathFollower 单步闭环控制输出契约。"""

    status: str                                          # FOLLOWING | ARRIVED | TELEPORT_REQUIRED | OFF_ROUTE | HALTED_LOW_CONFIDENCE | NO_PATH
    command: ControlCommand
    active_waypoint_index: int
    distance_to_waypoint: float
    distance_to_goal: float
    heading_error_deg: float
    cross_track_error: float
    is_off_route: bool
    move_keys: Tuple[str, ...] = ()


class PathFollower:
    """基于实时视觉位姿与 PID 航向纠偏的闭环路径跟随器。"""

    def __init__(
        self,
        config: Optional[FollowerConfig] = None,
        pid_controller: Optional[HeadingPIDController] = None,
        pid_config: Optional[PIDConfig] = None,
    ) -> None:
        self._config: FollowerConfig = config or FollowerConfig()
        self._pid: HeadingPIDController = pid_controller or HeadingPIDController(pid_config)
        self._path: Optional[PlannedPath] = None
        self._active_index: int = 0
        self._teleport_pending: bool = False

    @property
    def config(self) -> FollowerConfig:
        return self._config

    @property
    def pid(self) -> HeadingPIDController:
        return self._pid

    @property
    def active_path(self) -> Optional[PlannedPath]:
        return self._path

    @property
    def active_waypoint_index(self) -> int:
        return self._active_index

    def set_path(self, path: PlannedPath, teleport_completed: bool = False) -> None:
        """装载新规划路径并自动重置 PID 内部状态。"""
        self._path = path
        self._active_index = 1 if len(path.waypoints) > 1 else 0
        self._teleport_pending = bool(path.via_teleport_id) and not bool(teleport_completed)
        self._pid.reset()

    def confirm_teleport_completed(self) -> None:
        """上层完成流转之柱传送后调用，放行后续步行跟随段。"""
        self._teleport_pending = False
        self._pid.reset()

    def clear_path(self) -> None:
        self._path = None
        self._active_index = 0
        self._teleport_pending = False
        self._pid.reset()

    @staticmethod
    def _stop_command(reason: str) -> ControlCommand:
        return ControlCommand(
            move_vec=(0.0, 0.0),
            yaw_delta_deg=0.0,
            jump=False,
            interact_key=None,
            sprint=False,
            reason=reason,
        )

    def _is_approaching_sharp_corner(
        self,
        curr_idx: int,
        dist_to_wp: float,
        waypoints: Tuple[WorldCoord, ...],
    ) -> bool:
        if curr_idx <= 0 or curr_idx >= len(waypoints) - 1:
            return False
        if dist_to_wp > self._config.slowdown_distance_world:
            return False
        prev_wp = waypoints[curr_idx - 1]
        curr_wp = waypoints[curr_idx]
        next_wp = waypoints[curr_idx + 1]
        b1 = bearing_to_target_deg(prev_wp.x, prev_wp.y, curr_wp.x, curr_wp.y)
        b2 = bearing_to_target_deg(curr_wp.x, curr_wp.y, next_wp.x, next_wp.y)
        turn_angle = abs(shortest_angular_error_deg(b2, b1))
        return turn_angle >= self._config.corner_slowdown_angle_deg

    def step(
        self,
        pose: PoseEstimate,
        decision: Optional[LocalizationDecision] = None,
        dt_sec: float = 0.05,
    ) -> FollowStepResult:
        """根据当前实时位姿与定位置信度决策计算单步控制指令。"""
        if self._path is None or not self._path.waypoints:
            self._pid.reset()
            return FollowStepResult(
                status='NO_PATH',
                command=self._stop_command('no_active_path'),
                active_waypoint_index=0,
                distance_to_waypoint=math.inf,
                distance_to_goal=math.inf,
                heading_error_deg=0.0,
                cross_track_error=0.0,
                is_off_route=False,
                move_keys=(),
            )

        # 1. 安全前置门控：低置信度 / 不可信 / 缺失位姿立即停车并清空 PID 积分
        low_conf = (
            pose.confidence_level in (ConfidenceLevel.LOW, ConfidenceLevel.LOST)
            or pose.coord is None
            or pose.heading_deg is None
        )
        decision_halt = (
            decision is not None
            and (decision.should_halt_movement or not decision.is_pose_trusted)
        )
        if low_conf or decision_halt:
            self._pid.reset()
            return FollowStepResult(
                status='HALTED_LOW_CONFIDENCE',
                command=self._stop_command('low_confidence_halt'),
                active_waypoint_index=self._active_index,
                distance_to_waypoint=math.inf,
                distance_to_goal=math.inf,
                heading_error_deg=0.0,
                cross_track_error=0.0,
                is_off_route=False,
                move_keys=(),
            )

        # 2. 传送点首段未完成时暂停步行，交由协调器执行流转之柱传送
        if self._teleport_pending:
            self._pid.reset()
            return FollowStepResult(
                status='TELEPORT_REQUIRED',
                command=self._stop_command(f'teleport_required:{self._path.via_teleport_id}'),
                active_waypoint_index=self._active_index,
                distance_to_waypoint=math.inf,
                distance_to_goal=math.inf,
                heading_error_deg=0.0,
                cross_track_error=0.0,
                is_off_route=False,
                move_keys=(),
            )

        assert pose.coord is not None and pose.heading_deg is not None
        waypoints = self._path.waypoints
        goal_wp = waypoints[-1]
        if pose.coord.region_id != goal_wp.region_id:
            self._pid.reset()
            return FollowStepResult(
                status='OFF_ROUTE',
                command=self._stop_command('region_mismatch_off_route'),
                active_waypoint_index=self._active_index,
                distance_to_waypoint=math.inf,
                distance_to_goal=math.inf,
                heading_error_deg=0.0,
                cross_track_error=math.inf,
                is_off_route=True,
                move_keys=(),
            )

        # 3. 航点到达判定与连续推进
        while self._active_index < len(waypoints):
            is_final = (self._active_index == len(waypoints) - 1)
            radius = (
                self._config.final_arrival_radius
                if is_final else self._config.intermediate_arrival_radius
            )
            wp = waypoints[self._active_index]
            dist_wp = world_distance(pose.coord, wp)
            if dist_wp <= radius:
                if is_final:
                    self._pid.reset()
                    return FollowStepResult(
                        status='ARRIVED',
                        command=self._stop_command('arrived_at_goal'),
                        active_waypoint_index=self._active_index,
                        distance_to_waypoint=dist_wp,
                        distance_to_goal=dist_wp,
                        heading_error_deg=0.0,
                        cross_track_error=0.0,
                        is_off_route=False,
                        move_keys=(),
                    )
                self._active_index += 1
                self._pid.reset()
            else:
                break

        target_wp = waypoints[self._active_index]
        prev_wp = waypoints[max(0, self._active_index - 1)]
        dist_wp = world_distance(pose.coord, target_wp)
        dist_goal = world_distance(pose.coord, goal_wp)

        # 4. 横向偏航误差（CTE）检测
        cte = _point_to_segment_dist(
            float(pose.coord.x),
            float(pose.coord.y),
            float(prev_wp.x),
            float(prev_wp.y),
            float(target_wp.x),
            float(target_wp.y),
        )
        if cte > self._config.off_route_threshold_world:
            self._pid.reset()
            return FollowStepResult(
                status='OFF_ROUTE',
                command=self._stop_command(f'off_route_cte:{cte:.2f}'),
                active_waypoint_index=self._active_index,
                distance_to_waypoint=dist_wp,
                distance_to_goal=dist_goal,
                heading_error_deg=0.0,
                cross_track_error=cte,
                is_off_route=True,
                move_keys=(),
            )

        # 5. 闭环 PID 航向纠偏 + 弯道/临近终点防冲出移动律
        target_bearing = bearing_to_target_deg(
            pose.coord.x,
            pose.coord.y,
            target_wp.x,
            target_wp.y,
        )
        heading_error = shortest_angular_error_deg(target_bearing, pose.heading_deg)
        pid_out = self._pid.update(target_bearing, pose.heading_deg, dt_sec)
        yaw_cmd = pid_out * self._config.yaw_output_sign

        if abs(heading_error) >= self._config.turn_in_place_threshold_deg:
            move_vec = (0.0, 0.0)
            sprint = False
            move_keys: Tuple[str, ...] = ()
            reason = f'turn_in_place:err={heading_error:.1f}deg'
        else:
            move_vec = (0.0, 1.0)
            sharp_corner = self._is_approaching_sharp_corner(self._active_index, dist_wp, waypoints)
            sprint = (
                abs(heading_error) <= self._config.sprint_max_heading_error_deg
                and dist_goal > self._config.slowdown_distance_world
                and not sharp_corner
            )
            move_keys = ('W', 'SHIFT') if sprint else ('W',)
            reason = 'following_sprint' if sprint else 'following_walk'

        cmd = ControlCommand(
            move_vec=move_vec,
            yaw_delta_deg=yaw_cmd,
            jump=False,
            interact_key=None,
            sprint=sprint,
            reason=reason,
        )
        return FollowStepResult(
            status='FOLLOWING',
            command=cmd,
            active_waypoint_index=self._active_index,
            distance_to_waypoint=dist_wp,
            distance_to_goal=dist_goal,
            heading_error_deg=heading_error,
            cross_track_error=cte,
            is_off_route=False,
            move_keys=move_keys,
        )
