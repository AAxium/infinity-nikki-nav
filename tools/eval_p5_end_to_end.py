"""P5 阶段端到端全链路动态采集仿真基准脚本（零 OK-script、零 PySide6、零 pynput 依赖）。

全 Mock 输入、临时目录 WAL 数据库隔离执行，不向真实系统发送任何物理键鼠事件，不在工作区残留任何文件。
覆盖两大基准场景：
  - Scenario A：基于真实 `routes/` 去序种子（`wishfield` 1 区域 / 5 传送点 / 28 无序资源点）的多材料端到端采集闭环
    （含空点 `UNAVAILABLE_DEPLETED` 自动屏蔽重选、沿途新资源 `NEW_RESOURCE_DISCOVERED` 动态入库抢占、
    航线偏航 `OFF_ROUTE` 动态重算、交互拾取确认与数据库回写，直至配额 100% 达成 `COMPLETED`）。
  - Scenario B：控制台指令信箱物理级急停零粘滞熔断 + 全点位冷却耗尽安全退出（`NO_REACHABLE_TARGETS`）。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Dict, Optional, Set
import uuid

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import AppRuntimeConfig, AutonomousCollectorApp  # noqa: E402
from core.task import TaskState  # noqa: E402


def _make_empty_frame() -> np.ndarray:
    return np.full((540, 960, 3), (95, 125, 100), dtype=np.uint8)


def _make_material_frame(material_type: str, with_prompt: bool = True) -> np.ndarray:
    frame = _make_empty_frame()
    if material_type == 'stardust':
        cv2.circle(frame, (480, 310), 14, (240, 75, 245), -1)
    elif material_type == 'starlight_crystal':
        cv2.circle(frame, (480, 310), 14, (245, 220, 60), -1)
    elif material_type == 'blossoms':
        cv2.circle(frame, (480, 310), 14, (40, 215, 245), -1)
    if with_prompt:
        cv2.rectangle(frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(frame, (622, 287), (678, 298), (242, 242, 242), -1)
    return frame


def _run_scenario_a(routes_dir: Path) -> Dict[str, Any]:
    target_counts = {'stardust': 4, 'starlight_crystal': 2}
    dt = 0.1
    max_ticks = 6000

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg = AppRuntimeConfig(
            db_path=tmp / 'p5_e2e_a.db',
            routes_seed_dir=routes_dir,
            region_id='wishfield',
            telemetry_path=tmp / 'telemetry_a.json',
            control_inbox_path=tmp / 'inbox_a.json',
            dry_run=True,
            max_task_duration_sec=600.0,
            max_target_duration_sec=120.0,
            cell_size_world=10.0,
        )
        with AutonomousCollectorApp(cfg) as app:
            app.start_collection(target_counts=target_counts, now_ts=0.0)

            depleted_node_id: Optional[str] = None
            collected_world_nodes: Set[str] = set()
            en_route_injected = False
            off_route_injected = False
            valid_interact_targets: Set[str] = set()
            visited_states: Set[str] = {app.engine.state_machine.current_state.value}

            t0_wall = time.perf_counter()
            total_ticks = 0
            last_snap = app.engine._snapshot(0.0)

            for _ in range(max_ticks):
                total_ticks += 1
                st = app.engine.state_machine.current_state
                active = app.engine._active_target
                active_id = active.node_id if active is not None else None
                active_mat = active.material_type if active is not None else None

                # 在第 1 次有效采集完成后，于 NAVIGATING 阶段注入 1 次沿途新发现星光结晶
                frame = _make_empty_frame()
                if (
                    st == TaskState.NAVIGATING
                    and (not en_route_injected)
                    and last_snap.collections_succeeded >= 1
                ):
                    frame = _make_material_frame('starlight_crystal', with_prompt=False)
                    en_route_injected = True
                elif (
                    st == TaskState.NAVIGATING
                    and (not off_route_injected)
                    and last_snap.collections_succeeded >= 2
                    and app._dry_run_sim is not None
                ):
                    # 注入 1 次航线横向偏移（触发 OFF_ROUTE 动态重算并闭环收敛）
                    app._dry_run_sim.y += 18.0
                    off_route_injected = True
                elif st in (
                    TaskState.VERIFYING_PRESENCE,
                    TaskState.INTERACTING_COLLECT,
                    TaskState.CONFIRMING_COLLECTION,
                ) and active_id is not None and active_mat is not None:
                    # 首个到达的 stardust 点位模拟“已被采集/空点”（UNAVAILABLE_DEPLETED）
                    if depleted_node_id is None and active_mat == 'stardust':
                        depleted_node_id = active_id
                        collected_world_nodes.add(active_id)

                    if active_id not in collected_world_nodes:
                        valid_interact_targets.add(active_id)
                        if st == TaskState.VERIFYING_PRESENCE:
                            frame = _make_material_frame(active_mat, with_prompt=True)
                        else:
                            collected_world_nodes.add(active_id)
                            frame = _make_empty_frame()

                last_snap = app.tick(frame_bgr=frame, is_foreground=True, dt_sec=dt)
                visited_states.add(last_snap.state.value)
                if last_snap.state in (TaskState.COMPLETED, TaskState.ABORTED_SAFE):
                    break

            wall_clock_ms = (time.perf_counter() - t0_wall) * 1000.0
            visited_states.update(h.to_state.value for h in app.engine.state_machine.history)

            db = app._db
            assert db is not None
            logs = db.list_collection_logs(limit=100)
            confirmed_logs = [row for row in logs if int(row['success']) == 1]
            replan_events = db.list_replan_events(limit=100)

            collection_attempts = len(valid_interact_targets)
            collection_successes = int(last_snap.collections_succeeded)
            collection_success_rate = (
                collection_successes / float(collection_attempts)
                if collection_attempts > 0 else 0.0
            )
            mean_tick_ms = wall_clock_ms / float(max(1, total_ticks))

            return {
                'final_state': last_snap.state.value,
                'exit_reason': last_snap.exit_reason,
                'target_counts': dict(last_snap.target_counts),
                'collected_counts': dict(last_snap.collected_counts),
                'goal_completed': last_snap.state == TaskState.COMPLETED,
                'collection_attempts': collection_attempts,
                'collection_successes': collection_successes,
                'depleted_fallbacks': int(last_snap.collections_depleted),
                'collection_timeouts': int(last_snap.collections_timeout),
                'collection_success_rate': round(collection_success_rate, 4),
                'collection_success_rate_pct': round(collection_success_rate * 100.0, 2),
                'simulated_task_duration_sec': round(float(last_snap.elapsed_sec), 2),
                'total_ticks': total_ticks,
                'wall_clock_ms': round(wall_clock_ms, 2),
                'mean_tick_ms': round(mean_tick_ms, 4),
                'replan_count': int(last_snap.replan_count),
                'map_open_count': int(last_snap.map_open_count),
                'recovery_count': int(last_snap.recovery_count),
                'discovered_nodes_count': int(last_snap.discovered_nodes_count),
                'en_route_discovery_injected': en_route_injected,
                'off_route_perturbation_injected': off_route_injected,
                'db_confirmed_logs': len(confirmed_logs),
                'db_replan_events': len(replan_events),
                'visited_states_count': len(visited_states),
                'seed_stats': app.seed_stats,
                'sticky_keys_remaining': len(app.safe_input.keyboard.tracker.pressed_keys),
            }


def _run_scenario_b(routes_dir: Path) -> Dict[str, Any]:
    # B1: 控制台指令信箱急停熔断与零粘滞释放
    estop_aborted = False
    estop_zero_sticky = False
    estop_guard_stopped = False

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        inbox_path = tmp / 'inbox_b1.json'
        cfg = AppRuntimeConfig(
            db_path=tmp / 'p5_e2e_b1.db',
            routes_seed_dir=routes_dir,
            region_id='wishfield',
            telemetry_path=tmp / 'telemetry_b1.json',
            control_inbox_path=inbox_path,
            dry_run=True,
        )
        with AutonomousCollectorApp(cfg) as app:
            app.start_collection(target_counts={'stardust': 3}, now_ts=0.0)
            for _ in range(12):
                snap = app.tick(dt_sec=0.1)
                if snap.state == TaskState.NAVIGATING and app.safe_input.keyboard.tracker.pressed_keys:
                    break
            # 向指令信箱写入物理级急停指令
            inbox_path.write_text(
                json.dumps(
                    {
                        'commands': [
                            {
                                'id': uuid.uuid4().hex[:12],
                                'action': 'nav_emergency_stop',
                                'payload': {'reason': 'BENCHMARK_CONSOLE_ESTOP'},
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            abort_snap = app.tick(dt_sec=0.1)
            estop_aborted = abort_snap.state == TaskState.ABORTED_SAFE
            estop_guard_stopped = bool(app.safety_guard.is_stopped)
            estop_zero_sticky = len(app.safe_input.keyboard.tracker.pressed_keys) == 0

    # B2: 全区域资源均处于冷却态 -> 自动安全退出 NO_REACHABLE_TARGETS，不死循环
    exhausted_aborted = False
    exhausted_exit_reason = ''
    exhausted_ticks = 0

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        cfg2 = AppRuntimeConfig(
            db_path=tmp / 'p5_e2e_b2.db',
            routes_seed_dir=routes_dir,
            region_id='wishfield',
            telemetry_path=tmp / 'telemetry_b2.json',
            control_inbox_path=tmp / 'inbox_b2.json',
            dry_run=True,
        )
        with AutonomousCollectorApp(cfg2) as app2:
            now_ts = time.time()
            for node in app2.resource_manager.query_nodes(region_id='wishfield', now_ts=now_ts):
                app2.resource_manager.mark_collected(
                    node.node_id, actual_yield=1, now_ts=now_ts, respawn_seconds=86400.0
                )
            app2.start_collection(target_counts={'stardust': 1}, now_ts=now_ts)
            snap2 = app2.engine._snapshot(now_ts)
            for _ in range(15):
                exhausted_ticks += 1
                snap2 = app2.tick(dt_sec=0.1, now_ts=now_ts + exhausted_ticks * 0.1)
                if snap2.state == TaskState.ABORTED_SAFE:
                    break
            exhausted_aborted = snap2.state == TaskState.ABORTED_SAFE
            exhausted_exit_reason = snap2.exit_reason

    release_rate = 1.0 if (estop_aborted and estop_zero_sticky and estop_guard_stopped) else 0.0
    return {
        'estop_aborted_safe': estop_aborted,
        'estop_safety_guard_stopped': estop_guard_stopped,
        'estop_zero_sticky_keys': estop_zero_sticky,
        'estop_key_release_rate': release_rate,
        'estop_key_release_rate_pct': round(release_rate * 100.0, 2),
        'exhausted_cooldown_aborted_safe': exhausted_aborted,
        'exhausted_exit_reason': exhausted_exit_reason,
        'exhausted_ticks': exhausted_ticks,
    }


def run_p5_end_to_end_benchmark(routes_dir: Path = Path('routes')) -> Dict[str, Any]:
    """执行 P5 阶段端到端全链路仿真基准并返回结构化评测指标字典。"""
    resolved_routes = Path(routes_dir)
    if not resolved_routes.is_absolute():
        resolved_routes = REPO_ROOT / resolved_routes

    scenario_a = _run_scenario_a(resolved_routes)
    scenario_b = _run_scenario_b(resolved_routes)

    all_gates_passed = bool(
        scenario_a['goal_completed']
        and scenario_a['collected_counts'] == scenario_a['target_counts']
        and scenario_a['collection_success_rate_pct'] >= 95.0
        and scenario_a['depleted_fallbacks'] >= 1
        and scenario_a['discovered_nodes_count'] >= 1
        and scenario_a['sticky_keys_remaining'] == 0
        and scenario_b['estop_key_release_rate_pct'] == 100.0
        and scenario_b['exhausted_cooldown_aborted_safe']
        and scenario_b['exhausted_exit_reason'] == 'NO_REACHABLE_TARGETS'
    )

    return {
        'benchmark': 'p5_end_to_end_offline_simulation',
        'live_game_verified': False,
        'scenario_a': scenario_a,
        'scenario_b': scenario_b,
        'summary': {
            'final_state': scenario_a['final_state'],
            'collection_success_rate_pct': scenario_a['collection_success_rate_pct'],
            'simulated_task_duration_sec': scenario_a['simulated_task_duration_sec'],
            'wall_clock_ms': scenario_a['wall_clock_ms'],
            'mean_tick_ms': scenario_a['mean_tick_ms'],
            'replan_count': scenario_a['replan_count'],
            'map_open_count': scenario_a['map_open_count'],
            'estop_key_release_rate_pct': scenario_b['estop_key_release_rate_pct'],
            'all_gates_passed': all_gates_passed,
        },
    }


def main() -> int:
    result = run_p5_end_to_end_benchmark()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['summary']['all_gates_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
