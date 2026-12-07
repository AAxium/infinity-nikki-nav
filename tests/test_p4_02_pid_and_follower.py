"""P4-02 单元测试：PID 航向控制器与 2D 运动学闭环路径跟随器。"""
from __future__ import annotations

import ast
import math
from pathlib import Path
import unittest

from core.contracts import (
    ConfidenceLevel,
    LocalizationDecision,
    PlannedPath,
    PoseEstimate,
    RecoveryState,
    WorldCoord,
)
from core.movement import (
    FollowerConfig,
    HeadingPIDController,
    PIDConfig,
    PathFollower,
    bearing_to_target_deg,
    normalize_angle_deg,
    shortest_angular_error_deg,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class P402PurityAstTest(unittest.TestCase):
    """AST 门禁：确保 core/ 全包零禁用依赖。"""

    def test_core_zero_forbidden_imports(self) -> None:
        core_dir = REPO_ROOT / 'core'
        violations = []
        for py_file in sorted(core_dir.rglob('*.py')):
            tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split('.')[0]
                        if root in FORBIDDEN_ROOTS:
                            violations.append((str(py_file.relative_to(REPO_ROOT)), alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root = node.module.split('.')[0]
                    if root in FORBIDDEN_ROOTS:
                        violations.append((str(py_file.relative_to(REPO_ROOT)), node.module))
        self.assertEqual(violations, [], f'core/ 存在禁用导入: {violations}')


class HeadingPIDControllerTest(unittest.TestCase):
    """PID 角度环绕、抗积分饱和、微分先行与死区抑制测试。"""

    def test_angle_wrap_shortest_error_and_bearing_conventions(self) -> None:
        self.assertAlmostEqual(shortest_angular_error_deg(179.0, -179.0), -2.0, places=6)
        self.assertAlmostEqual(shortest_angular_error_deg(-179.0, 179.0), 2.0, places=6)
        self.assertAlmostEqual(bearing_to_target_deg(0.0, 0.0, 10.0, 0.0), 0.0, places=6)       # 正东 +x
        self.assertAlmostEqual(bearing_to_target_deg(0.0, 0.0, 0.0, -10.0), 90.0, places=6)     # 正北 -y
        self.assertAlmostEqual(bearing_to_target_deg(0.0, 0.0, 0.0, 10.0), -90.0, places=6)     # 正南 +y
        self.assertAlmostEqual(bearing_to_target_deg(0.0, 0.0, -10.0, 0.0), -180.0, places=6)   # 正西 -x

    def test_anti_windup_deadband_and_derivative_on_measurement(self) -> None:
        cfg = PIDConfig(
            kp=0.8,
            ki=0.2,
            kd=0.15,
            integral_limit=10.0,
            deadband_deg=2.0,
            max_output_deg=30.0,
        )
        pid = HeadingPIDController(cfg)

        # 死区抑制：误差 1.5° < 2.0° 输出严格为 0
        self.assertEqual(pid.update(10.0, 8.5, dt_sec=0.1), 0.0)

        # 持续大误差下积分受限在 integral_limit=10.0，不会无限累积
        for _ in range(50):
            out = pid.update(90.0, 0.0, dt_sec=0.1)
            self.assertLessEqual(abs(out), cfg.max_output_deg)
        self.assertAlmostEqual(pid.integral, 10.0, places=6)

        # 误差归零进入死区后输出立即归 0（无超调拖尾）
        self.assertEqual(pid.update(90.0, 89.0, dt_sec=0.1), 0.0)

        # 微分先行验证：测量值保持 0° 不变时，目标值从 0° 阶跃到 20°，微分项应为 0（无 Derivative Kick）
        pid.reset()
        pid.update(0.0, 0.0, dt_sec=0.1)
        out_step = pid.update(20.0, 0.0, dt_sec=0.1)
        expected_p_plus_i = cfg.kp * 20.0 + cfg.ki * (20.0 * 0.1)
        self.assertAlmostEqual(out_step, expected_p_plus_i, places=6)


class PathFollowerClosedLoopTest(unittest.TestCase):
    """2D 运动学闭环跟随、偏航检测、传送首段门控与低置信度安全停车测试。"""

    def test_2d_kinematic_closed_loop_polyline_with_90deg_turns(self) -> None:
        # 构造含两次 90° 急转弯的折线：正东 -> 正北(-y) -> 正东
        waypoints = (
            WorldCoord('r1', 0.0, 0.0),
            WorldCoord('r1', 30.0, 0.0),
            WorldCoord('r1', 30.0, -30.0),
            WorldCoord('r1', 60.0, -30.0),
        )
        path = PlannedPath(
            plan_id='sim_plan',
            target_node_id='sim_target',
            waypoints=waypoints,
            total_cost=90.0,
            turn_count=2,
        )
        follower = PathFollower(
            config=FollowerConfig(
                intermediate_arrival_radius=1.8,
                final_arrival_radius=1.0,
                off_route_threshold_world=6.0,
                turn_in_place_threshold_deg=65.0,
                sprint_max_heading_error_deg=18.0,
                slowdown_distance_world=4.0,
            ),
            pid_config=PIDConfig(kp=0.75, ki=0.02, kd=0.05, deadband_deg=1.5, max_output_deg=35.0),
        )
        follower.set_path(path)

        # 2D 质点运动仿真器（+x 东, +y 南, heading=0 东, +90 北）
        x, y, heading = 0.0, 0.0, 0.0
        dt = 0.1
        arrived = False
        saw_sprint_on_straight = False
        saw_no_sprint_near_goal = False
        saw_turn_in_place_or_slow_at_corner = False

        for step_idx in range(400):
            pose = PoseEstimate(
                coord=WorldCoord('r1', x, y),
                heading_deg=heading,
                confidence_level=ConfidenceLevel.HIGH,
                score=0.95,
                timestamp_monotonic=step_idx * dt,
            )
            res = follower.step(pose, dt_sec=dt)
            if res.status == 'ARRIVED':
                arrived = True
                break
            self.assertEqual(res.status, 'FOLLOWING', f'step={step_idx} 意外状态: {res}')

            if res.command.sprint:
                saw_sprint_on_straight = True
            if res.distance_to_goal <= 4.0 and not res.command.sprint:
                saw_no_sprint_near_goal = True
            if abs(res.heading_error_deg) > 30.0 and not res.command.sprint:
                saw_turn_in_place_or_slow_at_corner = True

            # 积分更新朝向与位置
            heading = normalize_angle_deg(heading + res.command.yaw_delta_deg)
            front = res.command.move_vec[1]
            if front > 0.1:
                speed = 12.0 if res.command.sprint else 6.0
                rad = math.radians(heading)
                x += speed * math.cos(rad) * dt
                y -= speed * math.sin(rad) * dt

        self.assertTrue(arrived, f'未在步数内到达终点，最终坐标=({x:.2f}, {y:.2f})')
        self.assertLessEqual(math.hypot(x - 60.0, y - (-30.0)), 1.0)
        self.assertTrue(saw_sprint_on_straight)
        self.assertTrue(saw_no_sprint_near_goal)
        self.assertTrue(saw_turn_in_place_or_slow_at_corner)

    def test_off_route_teleport_pending_and_low_confidence_halt(self) -> None:
        path = PlannedPath(
            plan_id='p_tp',
            target_node_id='n1',
            waypoints=(WorldCoord('r1', 0.0, 0.0), WorldCoord('r1', 50.0, 0.0)),
            total_cost=50.0,
            via_teleport_id='r1:tp_1',
        )
        follower = PathFollower(config=FollowerConfig(off_route_threshold_world=6.0))
        follower.set_path(path, teleport_completed=False)

        pose_ok = PoseEstimate(
            coord=WorldCoord('r1', 10.0, 0.0),
            heading_deg=0.0,
            confidence_level=ConfidenceLevel.HIGH,
            score=0.95,
        )

        # 传送未完成时必须返回 TELEPORT_REQUIRED 且零移动
        r_tp = follower.step(pose_ok, dt_sec=0.05)
        self.assertEqual(r_tp.status, 'TELEPORT_REQUIRED')
        self.assertEqual(r_tp.command.move_vec, (0.0, 0.0))

        # 确认传送完成后恢复正常跟随
        follower.confirm_teleport_completed()
        r_follow = follower.step(pose_ok, dt_sec=0.05)
        self.assertEqual(r_follow.status, 'FOLLOWING')
        self.assertEqual(r_follow.move_keys, ('W', 'SHIFT'))

        # 横向偏航 12.0 > 6.0 -> 立即上报 OFF_ROUTE
        pose_off = PoseEstimate(
            coord=WorldCoord('r1', 10.0, 12.0),
            heading_deg=0.0,
            confidence_level=ConfidenceLevel.HIGH,
            score=0.95,
        )
        r_off = follower.step(pose_off, dt_sec=0.05)
        self.assertEqual(r_off.status, 'OFF_ROUTE')
        self.assertTrue(r_off.is_off_route)
        self.assertAlmostEqual(r_off.cross_track_error, 12.0, places=5)
        self.assertEqual(r_off.command.move_vec, (0.0, 0.0))

        # 低置信度 / LOST 决策 -> 立即 HALTED_LOW_CONFIDENCE 零移动并清空 PID 积分
        low_decision = LocalizationDecision(
            confidence_level=ConfidenceLevel.LOW,
            confidence_score=0.25,
            recovery_state=RecoveryState.SHORT_RESAMPLE,
            should_halt_movement=True,
            is_pose_trusted=False,
            recommended_action='HALT_AND_RESAMPLE',
        )
        r_halt = follower.step(pose_ok, decision=low_decision, dt_sec=0.05)
        self.assertEqual(r_halt.status, 'HALTED_LOW_CONFIDENCE')
        self.assertEqual(r_halt.command.move_vec, (0.0, 0.0))
        self.assertEqual(r_halt.command.yaw_delta_deg, 0.0)
        self.assertEqual(follower.pid.integral, 0.0)


if __name__ == '__main__':
    unittest.main()
