"""P4 实时闭环导航与底层安全输入离线仿真基准脚本（零 OK-script、零 pynput、零物理键鼠发送）。

基于全 Mock SendInput 虚拟动力学闭环模型，在临时目录隔离的 SQLite WAL 数据库上评测：
  - 场景 A：多弯道障碍图带侧向扰动的连续多目标闭环跟随（路径到达率、平均 CTE、步数）
  - 场景 B：突发物理卡死四级脱困（Tier1→4 + 障碍绕行到达）与航线外侧强制偏航重规划到达
  - 场景 C：高速冲刺中失锁频控单次开图与 F12 急停全键释放硬门禁
  - 性能指标：单步控制循环平均耗时与 P95 耗时（ms）
"""
from __future__ import annotations

import ctypes
import json
import math
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Dict, List, Set, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import (  # noqa: E402
    ConfidenceLevel,
    LocalizationDecision,
    PoseEstimate,
    RecoveryState,
    ResourceNode,
    WorldCoord,
)
from core.input_ctrl import (  # noqa: E402
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_KEYUP,
    SCAN_CODES,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.mapping import (  # noqa: E402
    CoordinateTransform,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WorldBounds,
)
from core.movement import (  # noqa: E402
    FollowerConfig,
    NavControllerConfig,
    PIDConfig,
    PathFollower,
    RealtimeNavigationController,
    RecoveryConfig,
    UnstuckRecoveryController,
    UnstuckTier,
    normalize_angle_deg,
)
from core.planner import CollectionGoal, DynamicPlanner, ReplanConfig, ReplanTrigger  # noqa: E402
from core.resource import ResourceManager  # noqa: E402
from core.safety import SafetyGuard, VK_F12  # noqa: E402
from core.storage import NavDatabase  # noqa: E402


class _VirtualInputPlant:
    """全 Mock SendInput 虚拟动力学模型（严禁发送任何真实系统硬件事件）。"""

    def __init__(self, pixels_per_deg: float = 6.0) -> None:
        self.pixels_per_deg: float = float(pixels_per_deg)
        self.active_scans: Set[int] = set()
        self.pending_mouse_dx: int = 0
        self.key_down_counts: Dict[int, int] = {}
        self.total_events: int = 0

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        self.total_events += 1
        if inp.type == INPUT_KEYBOARD:
            scan = int(inp.ki.wScan)
            is_up = bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)
            if is_up:
                self.active_scans.discard(scan)
            else:
                self.active_scans.add(scan)
                self.key_down_counts[scan] = self.key_down_counts.get(scan, 0) + 1
        elif inp.type == INPUT_MOUSE:
            self.pending_mouse_dx += int(inp.mi.dx)
        return int(n_inputs)

    def key_downs(self, key_name: str) -> int:
        return self.key_down_counts.get(SCAN_CODES[key_name], 0)

    def integrate(
        self,
        x: float,
        y: float,
        heading_deg: float,
        dt_sec: float,
        *,
        lateral_drift_per_sec: float = 0.0,
        frozen: bool = False,
    ) -> Tuple[float, float, float]:
        yaw_delta = self.pending_mouse_dx / self.pixels_per_deg
        self.pending_mouse_dx = 0
        new_heading = normalize_angle_deg(heading_deg + yaw_delta)
        if frozen:
            return x, y, new_heading

        front = 0.0
        if SCAN_CODES['W'] in self.active_scans:
            front += 1.0
        if SCAN_CODES['S'] in self.active_scans:
            front -= 1.0
        side = 0.0
        if SCAN_CODES['D'] in self.active_scans:
            side += 1.0
        if SCAN_CODES['A'] in self.active_scans:
            side -= 1.0

        speed = 12.0 if (SCAN_CODES['SHIFT'] in self.active_scans) else 7.0
        rad = math.radians(new_heading)
        # 对齐全局坐标系 (+x 东, +y 南, heading=0 东, +90 北)
        fwd_x, fwd_y = math.cos(rad), -math.sin(rad)
        right_x, right_y = math.sin(rad), math.cos(rad)

        mag = math.hypot(front, side)
        if mag > 1e-6:
            nx = (fwd_x * front + right_x * side) / mag
            ny = (fwd_y * front + right_y * side) / mag
            x += nx * speed * dt_sec + right_x * lateral_drift_per_sec * dt_sec
            y += ny * speed * dt_sec + right_y * lateral_drift_per_sec * dt_sec
        return x, y, new_heading


def _make_ok_decision() -> LocalizationDecision:
    return LocalizationDecision(
        confidence_level=ConfidenceLevel.HIGH,
        confidence_score=0.95,
        recovery_state=RecoveryState.NORMAL_TRACKING,
        should_halt_movement=False,
        is_pose_trusted=True,
        recommended_action='CONTINUE',
    )


def _build_sim_stack(
    db: NavDatabase,
    plant: _VirtualInputPlant,
    pressed_vks: Set[int],
    *,
    with_barriers: bool = True,
):
    region = RegionDescriptor(
        region_id='sim_wf',
        name='闭环仿真区',
        base_map_path='',
        image_size=(300, 300),
        bounds=WorldBounds(0.0, 0.0, 300.0, 300.0),
        transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
    )
    registry = RegionRegistry()
    registry.register_region(region, set_active=True)
    tmap = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)
    if with_barriers:
        # 布置两道悬崖隔墙，迫使 A* 生成多弯道绕行路径
        tmap.set_rect_terrain(10, 4, 10, 18, TerrainType.CLIFF_IMPASSABLE)
        tmap.set_rect_terrain(20, 12, 20, 26, TerrainType.CLIFF_IMPASSABLE)

    mgr = ResourceManager(db)
    planner = DynamicPlanner(
        region_registry=registry,
        terrain_maps={'sim_wf': tmap},
        resource_manager=mgr,
        db=db,
        replan_config=ReplanConfig(off_route_threshold_world=7.0, off_route_cooldown_sec=0.5),
    )
    follower = PathFollower(
        config=FollowerConfig(
            intermediate_arrival_radius=2.2,
            final_arrival_radius=1.8,
            off_route_threshold_world=7.0,
            turn_in_place_threshold_deg=65.0,
            sprint_max_heading_error_deg=18.0,
            slowdown_distance_world=5.0,
        ),
        pid_config=PIDConfig(kp=0.80, ki=0.02, kd=0.05, deadband_deg=1.5, max_output_deg=35.0),
    )
    recovery = UnstuckRecoveryController(
        config=RecoveryConfig(
            stall_window_sec=0.4,
            min_progress_world=0.5,
            tier_attempt_duration_sec=0.4,
            obstacle_ahead_distance=20.0,
            obstacle_radius_world=12.0,
        )
    )
    guard = SafetyGuard(
        emergency_vks=(VK_F12,),
        key_state_fn=lambda vk: 0x8000 if vk in pressed_vks else 0,
    )
    kb = Win32KeyboardDriver(send_input_fn=plant, register_atexit=False, sleep_fn=lambda _: None)
    mouse = Win32MouseDriver(
        send_input_fn=plant,
        pixels_per_deg=plant.pixels_per_deg,
        max_step_pixels=240,
        sleep_fn=lambda _: None,
    )
    executor = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=mouse)
    ctrl = RealtimeNavigationController(
        planner=planner,
        follower=follower,
        recovery=recovery,
        executor=executor,
        db=db,
        config=NavControllerConfig(map_check_cooldown_sec=15.0, max_map_opens_per_task=5),
    )
    return ctrl, mgr, tmap, guard, kb


def run_p4_benchmark(routes_dir: str | Path = REPO_ROOT / 'routes') -> Dict[str, Any]:
    """运行 P4 三大离线闭环导航仿真基准并返回结构化指标（零物理输入、零工作区残留）。"""
    _ = routes_dir  # 保持与基准签名一致
    all_step_ms: List[float] = []
    ok_dec = _make_ok_decision()

    # ================= 场景 A：平坦与多弯道带侧向扰动连续多目标闭环跟随 =================
    with tempfile.TemporaryDirectory() as tmpdir_a:
        plant_a = _VirtualInputPlant(pixels_per_deg=6.0)
        vks_a: Set[int] = set()
        with NavDatabase(Path(tmpdir_a) / 'p4_a.db') as db_a:
            ctrl_a, mgr_a, _, _, _ = _build_sim_stack(db_a, plant_a, vks_a, with_barriers=True)
            targets_a = [
                ('t1', 55.0, 55.0),
                ('t2', 145.0, 125.0),
                ('t3', 165.0, 225.0),
                ('t4', 255.0, 185.0),
                ('t5', 245.0, 65.0),
            ]
            for tid, tx, ty in targets_a:
                mgr_a.upsert_node(
                    ResourceNode(tid, 'stardust', WorldCoord('sim_wf', tx, ty), est_qty=1, confidence=0.95),
                    now_ts=100.0,
                )

            goal_a = CollectionGoal(target_counts={'stardust': len(targets_a)})
            x, y, heading = 25.0, 25.0, 0.0
            dt = 0.1
            sim_t = 100.0
            ctes: List[float] = []
            steps_per_target: List[int] = []
            curr_steps = 0
            trigger = None

            for _ in range(1800):
                curr_steps += 1
                pose = PoseEstimate(
                    coord=WorldCoord('sim_wf', x, y),
                    heading_deg=heading,
                    confidence_level=ConfidenceLevel.HIGH,
                    score=0.95,
                    timestamp_monotonic=sim_t,
                )
                t0 = time.perf_counter()
                res = ctrl_a.step(pose, ok_dec, goal_a, is_foreground=True, dt_sec=dt, now_ts=sim_t, trigger=trigger)
                all_step_ms.append((time.perf_counter() - t0) * 1000.0)
                trigger = None

                if res.follow_result is not None and math.isfinite(res.follow_result.cross_track_error):
                    ctes.append(res.follow_result.cross_track_error)

                if res.status == 'GOAL_COMPLETED':
                    break
                if res.status == 'ARRIVED' and res.active_target is not None:
                    steps_per_target.append(curr_steps)
                    curr_steps = 0
                    mgr_a.mark_collected(res.active_target.node_id, actual_yield=1, now_ts=sim_t)
                    goal_a.collected_counts['stardust'] = goal_a.collected_counts.get('stardust', 0) + 1
                    trigger = ReplanTrigger.TARGET_COLLECTED
                    sim_t += dt
                    continue

                x, y, heading = plant_a.integrate(x, y, heading, dt, lateral_drift_per_sec=0.35)
                sim_t += dt

            arrived_a = ctrl_a.telemetry.arrived_count
            scenario_a = {
                'targets_attempted': len(targets_a),
                'targets_arrived': arrived_a,
                'arrival_rate': round((arrived_a / float(len(targets_a))) * 100.0, 2),
                'mean_cross_track_error': round(float(np.mean(ctes)) if ctes else 0.0, 3),
                'mean_steps_per_target': round(float(np.mean(steps_per_target)) if steps_per_target else 0.0, 1),
                'replan_count': ctrl_a.telemetry.replan_count,
                'map_open_count': ctrl_a.telemetry.map_open_count,
            }

    # ================= 场景 B：四级卡死脱困绕行 + 强制偏航重规划 =================
    with tempfile.TemporaryDirectory() as tmpdir_b:
        # B1: 卡死四级脱困 -> 注册前方硬障碍 -> A* 绕行到达
        plant_b1 = _VirtualInputPlant(pixels_per_deg=6.0)
        with NavDatabase(Path(tmpdir_b) / 'p4_b1.db') as db_b1:
            ctrl_b1, mgr_b1, tmap_b1, _, _ = _build_sim_stack(db_b1, plant_b1, set(), with_barriers=False)
            mgr_b1.upsert_node(
                ResourceNode('b1_goal', 'stardust', WorldCoord('sim_wf', 155.0, 55.0), est_qty=1, confidence=0.95),
                now_ts=200.0,
            )
            goal_b1 = CollectionGoal(target_counts={'stardust': 1})
            x, y, heading = 25.0, 55.0, 0.0
            dt = 0.2
            sim_t = 200.0
            frozen = False
            tier4_seen = False
            b1_arrived = False

            for idx in range(400):
                if idx == 5 and not tier4_seen:
                    frozen = True
                pose = PoseEstimate(
                    coord=WorldCoord('sim_wf', x, y),
                    heading_deg=heading,
                    confidence_level=ConfidenceLevel.HIGH,
                    score=0.95,
                    timestamp_monotonic=sim_t,
                )
                t0 = time.perf_counter()
                res = ctrl_b1.step(pose, ok_dec, goal_b1, is_foreground=True, dt_sec=dt, now_ts=sim_t)
                all_step_ms.append((time.perf_counter() - t0) * 1000.0)

                if res.recovery_output is not None and res.recovery_output.tier == UnstuckTier.TIER4_BLOCKED_ESCALATE:
                    tier4_seen = True
                    frozen = False
                if res.status == 'ARRIVED':
                    b1_arrived = True
                    break

                x, y, heading = plant_b1.integrate(x, y, heading, dt, frozen=frozen)
                sim_t += dt

            b1_ok = bool(tier4_seen and b1_arrived and len(tmap_b1.list_dynamic_obstacles()) >= 1)

        # B2: 强制偏航偏移 -> OFF_ROUTE 重算 -> 顺利到达
        plant_b2 = _VirtualInputPlant(pixels_per_deg=6.0)
        with NavDatabase(Path(tmpdir_b) / 'p4_b2.db') as db_b2:
            ctrl_b2, mgr_b2, _, _, _ = _build_sim_stack(db_b2, plant_b2, set(), with_barriers=False)
            mgr_b2.upsert_node(
                ResourceNode('b2_goal', 'stardust', WorldCoord('sim_wf', 135.0, 55.0), est_qty=1, confidence=0.95),
                now_ts=300.0,
            )
            goal_b2 = CollectionGoal(target_counts={'stardust': 1})
            x, y, heading = 25.0, 55.0, 0.0
            dt = 0.1
            sim_t = 300.0
            shifted = False
            b2_arrived = False

            for idx in range(350):
                if idx == 15 and not shifted:
                    y += 28.0
                    shifted = True
                pose = PoseEstimate(
                    coord=WorldCoord('sim_wf', x, y),
                    heading_deg=heading,
                    confidence_level=ConfidenceLevel.HIGH,
                    score=0.95,
                    timestamp_monotonic=sim_t,
                )
                t0 = time.perf_counter()
                res = ctrl_b2.step(pose, ok_dec, goal_b2, is_foreground=True, dt_sec=dt, now_ts=sim_t)
                all_step_ms.append((time.perf_counter() - t0) * 1000.0)
                if res.status == 'ARRIVED':
                    b2_arrived = True
                    break
                x, y, heading = plant_b2.integrate(x, y, heading, dt)
                sim_t += dt

            b2_ok = bool(b2_arrived and ctrl_b2.telemetry.replan_count >= 1)

        scenario_b = {
            'stuck_tier4_detour_arrived': b1_ok,
            'off_route_replan_arrived': b2_ok,
            'stuck_obstacles_registered': len(tmap_b1.list_dynamic_obstacles()),
            'off_route_replan_count': ctrl_b2.telemetry.replan_count,
        }

    # ================= 场景 C：失锁限流开图与 F12 急停安全门禁 =================
    with tempfile.TemporaryDirectory() as tmpdir_c:
        plant_c = _VirtualInputPlant(pixels_per_deg=6.0)
        vks_c: Set[int] = set()
        with NavDatabase(Path(tmpdir_c) / 'p4_c.db') as db_c:
            ctrl_c, mgr_c, _, guard_c, kb_c = _build_sim_stack(db_c, plant_c, vks_c, with_barriers=False)
            mgr_c.upsert_node(
                ResourceNode('c_goal', 'stardust', WorldCoord('sim_wf', 155.0, 55.0), est_qty=1, confidence=0.95),
                now_ts=400.0,
            )
            goal_c = CollectionGoal(target_counts={'stardust': 3})
            pose_ok = PoseEstimate(coord=WorldCoord('sim_wf', 25.0, 55.0), heading_deg=0.0, confidence_level=ConfidenceLevel.HIGH, score=0.95)

            # 1. 高速冲刺（W + SHIFT 按下）
            ctrl_c.step(pose_ok, ok_dec, goal_c, is_foreground=True, dt_sec=0.1, now_ts=400.0)
            sprint_active = kb_c.pressed_keys == {'W', 'SHIFT'}

            # 2. 注入连续 5 帧 LOST + REQUEST_SINGLE_MAP_CHECK（均在 15s 冷却窗口内）
            pose_lost = PoseEstimate(coord=None, heading_deg=None, confidence_level=ConfidenceLevel.LOST, score=0.0)
            dec_map = LocalizationDecision(
                confidence_level=ConfidenceLevel.LOST,
                confidence_score=0.0,
                recovery_state=RecoveryState.MAP_CHECK_REQUESTED,
                should_halt_movement=True,
                is_pose_trusted=False,
                recommended_action='REQUEST_SINGLE_MAP_CHECK',
            )
            lost_all_released = True
            for i in range(5):
                t0 = time.perf_counter()
                ctrl_c.step(pose_lost, dec_map, goal_c, is_foreground=True, dt_sec=0.5, now_ts=401.0 + i * 0.5)
                all_step_ms.append((time.perf_counter() - t0) * 1000.0)
                if kb_c.pressed_keys or plant_c.active_scans:
                    lost_all_released = False
            map_opens_in_cooldown = ctrl_c.telemetry.map_open_count

            # 3. 恢复定位重新冲刺，随后触发 F12 急停
            ctrl_c.step(pose_ok, ok_dec, goal_c, is_foreground=True, dt_sec=0.1, now_ts=410.0)
            vks_c.add(VK_F12)
            guard_c.poll_once()
            r_estop = ctrl_c.step(pose_ok, ok_dec, goal_c, is_foreground=True, dt_sec=0.1, now_ts=410.1)
            estop_released = (r_estop.status == 'HALTED_SAFETY' and kb_c.pressed_keys == set() and len(plant_c.active_scans) == 0)

            events_before = plant_c.total_events
            for i in range(5):
                ctrl_c.step(pose_ok, ok_dec, goal_c, is_foreground=True, dt_sec=0.1, now_ts=410.2 + i * 0.1)
            blocked_after_estop = (plant_c.total_events == events_before)

            c_ok = bool(sprint_active and lost_all_released and map_opens_in_cooldown == 1 and estop_released and blocked_after_estop)
            scenario_c = {
                'sprint_active_before_fault': sprint_active,
                'lost_all_keys_released': lost_all_released,
                'map_opens_in_cooldown': map_opens_in_cooldown,
                'm_key_downs_in_cooldown': plant_c.key_downs('M'),
                'estop_all_keys_released': estop_released,
                'blocked_after_estop': blocked_after_estop,
                'safety_release_rate': 100.0 if (lost_all_released and estop_released and blocked_after_estop) else 0.0,
            }

    recovery_checks = [b1_ok, b2_ok, c_ok]
    recovery_rate = round((sum(1 for x in recovery_checks if x) / float(len(recovery_checks))) * 100.0, 2)

    return {
        'scenario_a_disturbed_following': scenario_a,
        'scenario_b_unstuck_and_off_route': scenario_b,
        'scenario_c_lost_and_estop_safety': scenario_c,
        'summary': {
            'arrival_rate': scenario_a['arrival_rate'],
            'exception_recovery_rate': recovery_rate,
            'safety_release_rate': scenario_c['safety_release_rate'],
            'map_opens_in_cooldown': scenario_c['map_opens_in_cooldown'],
            'total_ticks_simulated': len(all_step_ms),
            'mean_step_ms': round(float(np.mean(all_step_ms)) if all_step_ms else 0.0, 4),
            'p95_step_ms': round(float(np.percentile(all_step_ms, 95)) if all_step_ms else 0.0, 4),
            'max_step_ms': round(max(all_step_ms) if all_step_ms else 0.0, 4),
        },
    }


def main() -> int:
    report = run_p4_benchmark()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
