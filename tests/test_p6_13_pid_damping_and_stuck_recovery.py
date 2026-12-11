"""P6-13 运动遥测录制、PID 转向防过冲阻尼与 3 级卡死脱困单元测试。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import tempfile
import unittest

from core.app import AppRuntimeConfig, AutonomousCollectorApp
from core.contracts import (
    ConfidenceLevel,
    ControlCommand,
    PlannedPath,
    PoseEstimate,
    ResourceNode,
    WorldCoord,
)
from core.input_ctrl import SafeInputExecutor, Win32KeyboardDriver, Win32MouseDriver
from core.movement.follower import FollowerConfig, PathFollower
from core.movement.pid import HeadingPIDController, PIDConfig, load_pid_damping_params
from core.movement.recovery import RecoveryConfig, UnstuckRecoveryController, UnstuckTier
from core.safety import SafetyGuard, VK_END, VK_F12
from start_nav import build_arg_parser
from tools.analyze_live_trace import analyze_trace_file, analyze_trace_records

REPO_ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_IMPORTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _collect_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split('.')[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split('.')[0])
    return found


class TestP613PidDampingAndStuckRecovery(unittest.TestCase):
    """P6-13 PID 阻尼/变化率平滑、3 级卡死脱困、急停零粘滞与运动遥测分析测试。"""

    def test_ast_zero_forbidden_dependencies(self) -> None:
        targets = list((REPO_ROOT / 'core').rglob('*.py')) + [
            REPO_ROOT / 'start_nav.py',
            REPO_ROOT / 'tools' / 'analyze_live_trace.py',
        ]
        violations: list[str] = []
        for p in targets:
            hits = _collect_imports(p) & FORBIDDEN_IMPORTS
            if hits:
                violations.append(f'{p.relative_to(REPO_ROOT)}: {sorted(hits)}')
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')

    def test_pid_deadzone_max_steer_slew_rate_and_turn_in_place(self) -> None:
        params = load_pid_damping_params(REPO_ROOT / 'configs' / 'v34_nav_params.json')
        self.assertAlmostEqual(params['heading_deadzone_deg'], 6.0)
        self.assertAlmostEqual(params['turn_in_place_threshold_deg'], 55.0)
        self.assertAlmostEqual(params['max_slew_rate_deg_per_step'], 12.0)

        pid = HeadingPIDController(
            PIDConfig(
                kp=1.0,
                ki=0.0,
                kd=0.0,
                deadband_deg=6.0,
                max_output_deg=35.0,
                max_slew_rate_deg_per_step=10.0,
                max_steer_dx=90.0,
                pixels_per_deg=6.0,  # 90 / 6 = 15.0 deg 上限
            )
        )
        # 1. 航向死区：|err| < 6.0° 输出 0
        self.assertEqual(pid.update(target_heading_deg=4.5, current_heading_deg=0.0, dt_sec=0.1), 0.0)

        # 2. 变化率限幅（slew-rate）：第一步从 0 最多跳变 10.0°，第二步受 max_steer_dx 限幅在 15.0°
        out1 = pid.update(target_heading_deg=40.0, current_heading_deg=0.0, dt_sec=0.1)
        self.assertAlmostEqual(out1, 10.0, places=3)
        out2 = pid.update(target_heading_deg=40.0, current_heading_deg=0.0, dt_sec=0.1)
        self.assertAlmostEqual(out2, 15.0, places=3)

        # 3. 反向突变时同样受 slew-rate 阻尼平滑
        out3 = pid.update(target_heading_deg=-40.0, current_heading_deg=0.0, dt_sec=0.1)
        self.assertAlmostEqual(out3, 5.0, places=3)

        # 4. PathFollower 大偏角（>55°）先原地减速转向，不按 W
        follower = PathFollower(
            config=FollowerConfig(turn_in_place_threshold_deg=55.0),
            pid_controller=pid,
        )
        path = PlannedPath(
            plan_id='p1',
            target_node_id='stoneville:starlight_pursuit:t1',
            waypoints=(WorldCoord('stoneville', 0.0, 0.0), WorldCoord('stoneville', 0.0, -50.0)),
            total_cost=50.0,
        )
        follower.set_path(path)
        pose_large_err = PoseEstimate(
            coord=WorldCoord('stoneville', 0.0, 0.0),
            heading_deg=0.0,  # 目标正北 +90°，偏角 90° > 55°
            score=0.9,
            confidence_level=ConfidenceLevel.HIGH,
        )
        step_res = follower.step(pose_large_err, dt_sec=0.1)
        self.assertEqual(step_res.command.move_vec, (0.0, 0.0))
        self.assertIn('turn_in_place', step_res.command.reason)
        self.assertNotEqual(step_res.command.yaw_delta_deg, 0.0)

    def test_3tier_stuck_recovery_progression_reset_and_f12_estop(self) -> None:
        rec = UnstuckRecoveryController(
            RecoveryConfig(
                stall_window_sec=2.5,
                min_progress_world=2.0,
                staged_3tier_mode=True,
                tier1_jump_observe_sec=1.5,
                tier2_backoff_sec=0.35,
                tier2_strafe_sec=0.60,
                recovery_progress_world=2.0,
            )
        )
        stuck_pose = PoseEstimate(
            coord=WorldCoord('stoneville', 10.0, 10.0),
            heading_deg=0.0,
            score=0.9,
            confidence_level=ConfidenceLevel.HIGH,
        )

        # 持续前进 2.5s 位移 < 2.0 -> 触发 1 级（过矮障：W + Space 跳跃 1 次）
        out = None
        for i in range(26):
            out = rec.update(stuck_pose, is_commanding_movement=True, is_pose_trusted=True, dt_sec=0.1, now_ts=i * 0.1)
        assert out is not None
        self.assertTrue(out.is_intervening)
        self.assertEqual(out.tier, UnstuckTier.TIER1_JUMP)
        self.assertTrue(out.override_command.jump)
        self.assertEqual(out.override_command.move_vec, (0.0, 1.0))

        # 1 级后续帧保持 W 不重复跳，满 1.5s 无位移后升入 2 级（先后退 S 0.35s，再侧移+跳跃）
        saw_stage2_backoff = False
        saw_stage2_strafe = False
        stage3_out = None
        t = 2.6
        for _ in range(30):
            t += 0.1
            out = rec.update(stuck_pose, is_commanding_movement=True, is_pose_trusted=True, dt_sec=0.1, now_ts=t)
            if out.tier == UnstuckTier.TIER2_STRAFE and out.override_command is not None:
                if out.override_command.reason == 'unstuck_stage2_backoff':
                    saw_stage2_backoff = True
                    self.assertEqual(out.override_command.move_vec, (0.0, -1.0))
                elif out.override_command.reason == 'unstuck_stage2_strafe_jump':
                    saw_stage2_strafe = True
                    self.assertEqual(out.override_command.move_vec[1], 0.0)
            if out.tier == UnstuckTier.TIER4_BLOCKED_ESCALATE:
                stage3_out = out
                break

        self.assertTrue(saw_stage2_backoff)
        self.assertTrue(saw_stage2_strafe)
        self.assertIsNotNone(stage3_out)
        assert stage3_out is not None
        self.assertTrue(stage3_out.request_target_reselect)
        self.assertIsNotNone(stage3_out.obstacle_to_register)

        # 验证脱困成功后立即重置计时器
        for i in range(26):
            rec.update(stuck_pose, is_commanding_movement=True, is_pose_trusted=True, dt_sec=0.1, now_ts=10.0 + i * 0.1)
        self.assertEqual(rec.active_tier, UnstuckTier.TIER1_JUMP)
        moved_pose = PoseEstimate(
            coord=WorldCoord('stoneville', 13.5, 10.0),
            heading_deg=0.0,
            score=0.9,
            confidence_level=ConfidenceLevel.HIGH,
        )
        res_ok = rec.update(moved_pose, is_commanding_movement=True, is_pose_trusted=True, dt_sec=0.1, now_ts=12.7)
        self.assertFalse(res_ok.is_intervening)
        self.assertEqual(rec.active_tier, UnstuckTier.NONE)

        # 验证 F12 急停打断脱困时零按键粘滞
        guard = SafetyGuard(emergency_vks=(VK_F12, VK_END), key_state_fn=lambda _: 0, watch_signal_file=False)
        kb = Win32KeyboardDriver(send_input_fn=lambda n, _p, _c: n, register_atexit=False, sleep_fn=lambda _: None)
        mouse = Win32MouseDriver(send_input_fn=lambda n, _p, _c: n, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)
        ok, _ = exe.execute_command(ControlCommand(move_vec=(0.0, 1.0), jump=True), is_foreground=True)
        self.assertTrue(ok)
        self.assertIn('W', kb.pressed_keys)
        guard.trigger_estop('hotkey:VK_F12')
        ok2, reason2 = exe.execute_command(ControlCommand(move_vec=(1.0, 0.0)), is_foreground=True)
        self.assertFalse(ok2)
        self.assertIn('estop', reason2)
        self.assertEqual(kb.pressed_keys, set())

    def test_trace_recording_and_analyze_live_trace(self) -> None:
        parser = build_arg_parser()
        args = parser.parse_args(['--dry-run', '--trace-movement', '--goal', 'starlight_pursuit=1'])
        self.assertTrue(args.trace_movement)

        with tempfile.TemporaryDirectory() as td:
            trace_dir = Path(td) / 'traces'
            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=REPO_ROOT / 'maps' / 'wishfield',
                maps_root=None,
                learned_world_json=None,
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=True,
                trace_movement=True,
                trace_dir=trace_dir,
            )
            with AutonomousCollectorApp(cfg) as app:
                app.resource_manager.upsert_node(
                    ResourceNode(
                        node_id='wishfield:starlight_pursuit:t1',
                        material_type='starlight_pursuit',
                        coord=WorldCoord('wishfield', 100.0, 100.0),
                        est_qty=1,
                        confidence=0.95,
                    ),
                    now_ts=0.0,
                )
                app.start_collection({'starlight_pursuit': 1}, now_ts=0.0)
                for _ in range(5):
                    app.tick(dt_sec=0.1)
                tf = app.trace_file_path
                self.assertIsNotNone(tf)
                assert tf is not None
                self.assertTrue(tf.is_file())
            report = analyze_trace_file(tf)
            self.assertEqual(report['total_samples'], 5)

        # 精确校验振荡率、有效奔跑占比、卡死次数与单点耗时统计
        synthetic = [
            {'ts': 0.0, 'state': 'NAVIGATING', 'heading_err_deg': 10.0, 'steer_dx': 12.0, 'forward_held': True, 'displacement_2s': 3.0, 'recovery_stage': 'NONE', 'collections_succeeded': 0},
            {'ts': 1.0, 'state': 'NAVIGATING', 'heading_err_deg': -10.0, 'steer_dx': -12.0, 'forward_held': True, 'displacement_2s': 3.2, 'recovery_stage': 'NONE', 'collections_succeeded': 0},
            {'ts': 2.0, 'state': 'NAVIGATING', 'heading_err_deg': 8.0, 'steer_dx': 9.0, 'forward_held': True, 'displacement_2s': 0.5, 'recovery_stage': 'TIER1_JUMP', 'collections_succeeded': 0},
            {'ts': 3.0, 'state': 'NAVIGATING', 'heading_err_deg': 4.0, 'steer_dx': 5.0, 'forward_held': True, 'displacement_2s': 2.5, 'recovery_stage': 'NONE', 'collections_succeeded': 1},
            {'ts': 4.0, 'state': 'NAVIGATING', 'heading_err_deg': -6.0, 'steer_dx': -8.0, 'forward_held': True, 'displacement_2s': 2.8, 'recovery_stage': 'NONE', 'collections_succeeded': 1},
            {'ts': 6.0, 'state': 'NAVIGATING', 'heading_err_deg': 2.0, 'steer_dx': 0.0, 'forward_held': True, 'displacement_2s': 3.1, 'recovery_stage': 'NONE', 'collections_succeeded': 2},
        ]
        summary = analyze_trace_records(synthetic)
        self.assertEqual(summary['steer_sign_flips'], 3)
        self.assertAlmostEqual(summary['steer_flip_rate_hz'], 0.5, places=3)
        self.assertAlmostEqual(summary['effective_run_ratio'], 5.0 / 6.0, places=3)
        self.assertEqual(summary['stuck_recovery_events'], 1)
        self.assertEqual(summary['collections_completed'], 2)
        self.assertAlmostEqual(summary['mean_collection_time_sec'], 3.0, places=3)


if __name__ == '__main__':
    unittest.main()
