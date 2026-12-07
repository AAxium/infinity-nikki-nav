"""P3 双层动态路线规划器离线仿真基准评测脚本（零 OK-script 依赖）。

基于真实 `routes/` 去序迁移出的 `wishfield` 区域、5 个流转之柱传送点与 28 个无序独立资源节点，
在临时目录隔离的 SQLite WAL 数据库上评测：
  - 场景 A：多材料配额连续动态调度（L1+L2 规划耗时、资源选择效率、传送加速比）
  - 场景 B：全部 7 类动态重规划事件全覆盖压测与 `replan_events` 审计落库验证
  - 场景 C：滞回防震荡与 L1-L2 不可达自动顺位降级压测
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import tempfile
from typing import Any, Dict, List

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import ResourceNode, ResourceStatus, WorldCoord  # noqa: E402
from core.mapping import (  # noqa: E402
    CoordinateTransform,
    DynamicObstacle,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WorldBounds,
)
from core.planner import (  # noqa: E402
    CollectionGoal,
    DynamicPlanner,
    PathfinderConfig,
    ReplanConfig,
    ReplanTrigger,
    SelectionContext,
    TargetSelectionPolicy,
    TargetSelector,
)
from core.resource import ResourceManager  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from tools.migrate_legacy_routes import extract_legacy_seed  # noqa: E402


def _build_wishfield_terrain(region: RegionDescriptor, keep_clear_coords: List[WorldCoord]) -> TerrainMap:
    """构建含道路、草地、浅水与不可通行悬崖障碍带的 wishfield 仿真地形图。"""
    tmap = TerrainMap.create_passable_default(
        region=region,
        cell_size_world=12.0,
        default_terrain=TerrainType.FLAT_GRASS,
    )
    gw, gh = tmap.grid_width, tmap.grid_height
    # 铺设东西/南北主干道路带
    tmap.set_rect_terrain(0, gh // 2 - 1, gw - 1, gh // 2 + 1, TerrainType.ROAD)
    tmap.set_rect_terrain(gw // 2 - 1, 0, gw // 2 + 1, gh - 1, TerrainType.ROAD)
    # 铺设代表性浅水区与悬崖屏障带
    tmap.set_rect_terrain(gw // 4, gh // 4, gw // 4 + 4, gh // 4 + 3, TerrainType.SHALLOW_WATER)
    tmap.set_rect_terrain(gw // 3, gh // 2 + 4, gw // 3 + 1, gh - 4, TerrainType.CLIFF_IMPASSABLE)
    tmap.set_rect_terrain(2 * gw // 3, 4, 2 * gw // 3 + 1, gh // 2 - 4, TerrainType.CLIFF_IMPASSABLE)

    # 保证传送点与种子资源点所在栅格及其紧邻一格不被合成地形意外覆盖为悬崖
    for c in keep_clear_coords:
        if c.region_id != region.region_id or not region.bounds.contains(c):
            continue
        gx, gy = tmap.world_to_grid(c)
        tmap.set_rect_terrain(gx - 1, gy - 1, gx + 1, gy + 1, TerrainType.FLAT_GRASS)
    return tmap


def _percentile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    return float(np.percentile(np.asarray(values, dtype=np.float64), q))


def run_p3_benchmark(routes_dir: str | Path = REPO_ROOT / 'routes') -> Dict[str, Any]:
    """运行 P3 全部 3 类离线仿真基准并返回结构化指标字典（零工作区文件残留）。"""
    extracted = extract_legacy_seed(routes_dir, region_id='wishfield', merge_radius=3.0)
    registry: RegionRegistry = extracted['region_registry']
    wp_graph = extracted['waypoint_graph']
    seed_nodes: List[ResourceNode] = extracted['resources']
    region = registry.get_region('wishfield')
    assert region is not None

    keep_clear = [n.coord for n in seed_nodes] + [tp.coord for tp in wp_graph.list_nodes(region_id='wishfield')]

    # ================= 场景 A：多材料配额连续动态调度 =================
    with tempfile.TemporaryDirectory() as tmpdir_a:
        db_a_path = Path(tmpdir_a) / 'p3_bench_a.db'
        tmap_a = _build_wishfield_terrain(region, keep_clear)
        with NavDatabase(db_a_path) as db_a:
            mgr_a = ResourceManager(db_a)
            for node in seed_nodes:
                mgr_a.upsert_node(node, now_ts=1000.0)

            mat_counts: Dict[str, int] = {}
            for node in seed_nodes:
                mat_counts[node.material_type] = mat_counts.get(node.material_type, 0) + node.expected_yield
            target_counts = {
                mat: min(cnt, 8 if mat == 'stardust' else 4)
                for mat, cnt in sorted(mat_counts.items())
            }
            goal_a = CollectionGoal(target_counts=target_counts, allow_teleport=True)

            planner_a = DynamicPlanner(
                region_registry=registry,
                terrain_maps={'wishfield': tmap_a},
                waypoint_graph=wp_graph,
                resource_manager=mgr_a,
                db=db_a,
                selection_policy=TargetSelectionPolicy(move_speed_world_per_sec=12.0, teleport_overhead_sec=4.0),
                pathfinder_config=PathfinderConfig(move_speed_world_per_sec=12.0),
            )

            player_pos = WorldCoord('wishfield', -283.0, 25.0)
            sim_ts = 1000.0
            planning_times_ms: List[float] = []
            step_efficiencies: List[float] = []
            total_yield = 0
            total_est_time_sec = 0.0
            teleport_triggers = 0
            tp_saving_ratios: List[float] = []
            collected_ids: List[str] = []

            cur_target = None
            cur_path = None
            trigger = None
            pf_a = planner_a.get_pathfinder('wishfield')
            assert pf_a is not None

            for _ in range(len(seed_nodes) + 5):
                res = planner_a.plan_next(
                    player_pos,
                    goal_a,
                    current_target=cur_target,
                    current_path=cur_path,
                    trigger=trigger,
                    now_ts=sim_ts,
                )
                if res.goal_completed:
                    break
                if not res.has_plan or res.selected_target is None or res.path_result is None:
                    break

                planning_times_ms.append(res.total_planning_ms)
                eff_yield = res.selected_target.expected_yield
                est_time = max(1e-3, res.path_result.estimated_time_sec + 2.0)
                step_efficiencies.append(eff_yield / est_time)
                total_yield += eff_yield
                total_est_time_sec += est_time

                if res.path_result.mode == 'TELEPORT_THEN_WALK':
                    teleport_triggers += 1
                    walk_only = pf_a.plan_walk_path(player_pos, res.selected_target.coord, now_monotonic=sim_ts)
                    if walk_only.reachable and walk_only.estimated_time_sec > 0.0:
                        saving = (walk_only.estimated_time_sec - res.path_result.estimated_time_sec) / walk_only.estimated_time_sec
                        tp_saving_ratios.append(max(0.0, saving))

                # 模拟到达并成功采集
                sim_ts += est_time
                mgr_a.mark_collected(res.selected_target.node_id, actual_yield=eff_yield, now_ts=sim_ts)
                mat = res.selected_target.material_type
                goal_a.collected_counts[mat] = goal_a.collected_counts.get(mat, 0) + eff_yield
                collected_ids.append(res.selected_target.node_id)
                player_pos = res.selected_target.coord
                cur_target = res.selected_target
                cur_path = res.planned_path
                trigger = ReplanTrigger.TARGET_COLLECTED

            scenario_a = {
                'target_counts': target_counts,
                'collected_counts': dict(goal_a.collected_counts),
                'goal_completed': goal_a.is_completed(),
                'plans_executed': len(planning_times_ms),
                'mean_planning_ms': round(float(np.mean(planning_times_ms)) if planning_times_ms else 0.0, 3),
                'p95_planning_ms': round(_percentile(planning_times_ms, 95), 3),
                'max_planning_ms': round(max(planning_times_ms) if planning_times_ms else 0.0, 3),
                'mean_resource_efficiency_per_sec': round(
                    float(np.mean(step_efficiencies)) if step_efficiencies else 0.0, 4
                ),
                'overall_yield_per_min': round(
                    (total_yield / total_est_time_sec) * 60.0 if total_est_time_sec > 0 else 0.0, 3
                ),
                'teleport_triggers': teleport_triggers,
                'avg_teleport_time_saving_ratio': round(
                    float(np.mean(tp_saving_ratios)) if tp_saving_ratios else 0.0, 4
                ),
                'replan_events_logged_a': len(db_a.list_replan_events(region_id='wishfield')),
            }

    # ================= 场景 B：全部 7 类动态重规划事件全覆盖压测 =================
    with tempfile.TemporaryDirectory() as tmpdir_b:
        db_b_path = Path(tmpdir_b) / 'p3_bench_b.db'
        alt_region = RegionDescriptor(
            region_id='star_sea_alt',
            name='备用测试区',
            base_map_path='',
            image_size=(200, 200),
            bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
            transform=CoordinateTransform.from_linear(),
        )
        reg_b = RegionRegistry()
        reg_b.register_region(region, set_active=True)
        reg_b.register_region(alt_region)
        tmap_b_wf = _build_wishfield_terrain(region, keep_clear)
        tmap_b_alt = TerrainMap.create_passable_default(alt_region, cell_size_world=10.0, default_terrain=TerrainType.ROAD)

        with NavDatabase(db_b_path) as db_b:
            mgr_b = ResourceManager(db_b)
            for node in seed_nodes:
                mgr_b.upsert_node(node, now_ts=2000.0)
            mgr_b.upsert_node(
                ResourceNode('alt:stardust:1', 'stardust', WorldCoord('star_sea_alt', 80.0, 80.0), est_qty=2, confidence=0.95),
                now_ts=2000.0,
            )

            planner_b = DynamicPlanner(
                region_registry=reg_b,
                terrain_maps={'wishfield': tmap_b_wf, 'star_sea_alt': tmap_b_alt},
                waypoint_graph=wp_graph,
                resource_manager=mgr_b,
                db=db_b,
                replan_config=ReplanConfig(off_route_threshold_world=15.0, off_route_cooldown_sec=1.0),
            )
            goal_b = CollectionGoal(target_counts={'stardust': 10}, allow_teleport=True)
            pos_b = WorldCoord('wishfield', 145.0, 5.0)
            base_plan = planner_b.plan_next(pos_b, goal_b, now_ts=2000.0)
            assert base_plan.has_plan and base_plan.selected_target is not None and base_plan.planned_path is not None

            checks: Dict[str, bool] = {}

            # 1. NEW_RESOURCE_DISCOVERED（更近高优点触发切换）
            near_disc = mgr_b.report_discovered_node(
                'stardust',
                WorldCoord('wishfield', pos_b.x + 5.0, pos_b.y + 2.0),
                confidence=0.99,
                merge_radius=1.0,
                now_ts=2002.0,
            )
            r_disc = planner_b.plan_next(
                pos_b, goal_b,
                current_target=base_plan.selected_target,
                current_path=base_plan.planned_path,
                trigger=ReplanTrigger.NEW_RESOURCE_DISCOVERED,
                discovered_node=near_disc,
                now_ts=2002.0,
            )
            checks['NEW_RESOURCE_DISCOVERED'] = bool(
                r_disc.replan_decision.should_replan and r_disc.selected_target and r_disc.selected_target.node_id == near_disc.node_id
            )

            # 2. TARGET_COLLECTED
            mgr_b.mark_collected(near_disc.node_id, actual_yield=1, now_ts=2005.0)
            r_col = planner_b.plan_next(
                near_disc.coord, goal_b,
                current_target=r_disc.selected_target,
                current_path=r_disc.planned_path,
                trigger=ReplanTrigger.TARGET_COLLECTED,
                now_ts=2005.0,
            )
            checks['TARGET_COLLECTED'] = bool(
                r_col.has_plan and r_col.selected_target and r_col.selected_target.node_id != near_disc.node_id
            )

            # 3. OFF_ROUTE（保目标仅重算路径）
            assert r_col.selected_target is not None and r_col.planned_path is not None
            dev_pos = WorldCoord('wishfield', near_disc.coord.x + 30.0, near_disc.coord.y + 30.0)
            r_off = planner_b.plan_next(
                dev_pos, goal_b,
                current_target=r_col.selected_target,
                current_path=r_col.planned_path,
                trigger=ReplanTrigger.OFF_ROUTE,
                last_replan_ts=2005.0,
                now_ts=2010.0,
            )
            checks['OFF_ROUTE'] = bool(
                r_off.has_plan
                and r_off.replan_decision.replan_scope == 'PATH_ONLY'
                and r_off.selected_target is not None
                and r_off.selected_target.node_id == r_col.selected_target.node_id
            )

            # 4. PATH_BLOCKED
            obs_b = DynamicObstacle(
                obstacle_id='bench_obs_1',
                region_id='wishfield',
                center=WorldCoord('wishfield', dev_pos.x + 15.0, dev_pos.y),
                radius_world=10.0,
                is_hard_block=True,
                reason='bench_block',
                created_at=2012.0,
                expires_at=2600.0,
            )
            r_blk = planner_b.plan_next(
                dev_pos, goal_b,
                current_target=r_off.selected_target,
                current_path=r_off.planned_path,
                trigger=ReplanTrigger.PATH_BLOCKED,
                new_obstacle=obs_b,
                now_ts=2012.0,
            )
            checks['PATH_BLOCKED'] = bool(
                r_blk.has_plan and not tmap_b_wf.is_passable(obs_b.center, now_monotonic=2013.0)
            )

            # 5. TARGET_UNAVAILABLE
            assert r_blk.selected_target is not None
            prev_id = r_blk.selected_target.node_id
            r_unav = planner_b.plan_next(
                dev_pos, goal_b,
                current_target=r_blk.selected_target,
                current_path=r_blk.planned_path,
                trigger=ReplanTrigger.TARGET_UNAVAILABLE,
                unavailable_reason='already_collected',
                now_ts=2015.0,
            )
            checks['TARGET_UNAVAILABLE'] = bool(
                r_unav.has_plan
                and r_unav.selected_target is not None
                and r_unav.selected_target.node_id != prev_id
                and mgr_b.get_node(prev_id).status == ResourceStatus.UNAVAILABLE
            )

            # 6. GOAL_CHANGED
            goal_starlight = CollectionGoal(target_counts={'starlight_crystal': 3}, allow_teleport=True)
            r_goal = planner_b.plan_next(
                dev_pos, goal_starlight,
                current_target=r_unav.selected_target,
                current_path=r_unav.planned_path,
                trigger=ReplanTrigger.GOAL_CHANGED,
                now_ts=2020.0,
            )
            checks['GOAL_CHANGED'] = bool(
                r_goal.has_plan
                and r_goal.selected_target is not None
                and r_goal.selected_target.material_type == 'starlight_crystal'
            )

            # 7. REGION_CHANGED
            goal_alt = CollectionGoal(target_counts={'stardust': 2}, allowed_regions={'star_sea_alt'})
            r_reg = planner_b.plan_next(
                WorldCoord('star_sea_alt', 15.0, 15.0), goal_alt,
                current_target=r_goal.selected_target,
                current_path=r_goal.planned_path,
                trigger=ReplanTrigger.REGION_CHANGED,
                now_ts=2025.0,
            )
            checks['REGION_CHANGED'] = bool(
                r_reg.has_plan
                and r_reg.selected_target is not None
                and r_reg.selected_target.node_id == 'alt:stardust:1'
            )

            passed_events = sum(1 for ok in checks.values() if ok)
            audit_total = len(db_b.list_replan_events())
            scenario_b = {
                'events_tested': len(checks),
                'events_passed': passed_events,
                'replan_accuracy': round((passed_events / float(len(checks))) * 100.0, 2),
                'event_results': checks,
                'audit_replan_events_logged': audit_total,
            }

    # ================= 场景 C：防震荡与不可达降级压测 =================
    with NavDatabase(':memory:') as db_c:
        mgr_c = ResourceManager(db_c)
        test_reg = RegionDescriptor(
            region_id='c_reg',
            name='压测区',
            base_map_path='',
            image_size=(200, 200),
            bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
            transform=CoordinateTransform.from_linear(),
        )
        reg_c = RegionRegistry()
        reg_c.register_region(test_reg, set_active=True)
        tmap_c = TerrainMap.create_passable_default(test_reg, cell_size_world=10.0, default_terrain=TerrainType.ROAD)

        # C1: 滞回防震荡（相近双点连续 10 轮评估零切换）
        n_a = ResourceNode('c_a', 'stardust', WorldCoord('c_reg', 100.0, 50.0), est_qty=2, confidence=0.90)
        n_b = ResourceNode('c_b', 'stardust', WorldCoord('c_reg', 95.0, 50.0), est_qty=2, confidence=0.90)
        selector_c = TargetSelector(policy=TargetSelectionPolicy(move_speed_world_per_sec=10.0, hysteresis_bonus_ratio=0.15))
        oscillations = 0
        locked = 'c_a'
        for tick in range(10):
            dx = (tick % 2) * 0.5
            best = selector_c.select_best_target(
                SelectionContext(
                    player_coord=WorldCoord('c_reg', dx, 50.0),
                    goal=CollectionGoal(target_counts={'stardust': 10}),
                    current_target_id=locked,
                ),
                candidate_nodes=[n_a, n_b],
            )
            if best is None or best.node_id != locked:
                oscillations += 1

        # C2: 假最优目标被悬崖完全围死 -> 自动顺位降级至次优可达点
        mgr_c.upsert_node(ResourceNode('fake_best_trapped', 'stardust', WorldCoord('c_reg', 45.0, 55.0), est_qty=4, confidence=0.99), now_ts=100.0)
        mgr_c.upsert_node(ResourceNode('runner_up_ok', 'stardust', WorldCoord('c_reg', 115.0, 55.0), est_qty=1, confidence=0.90), now_ts=100.0)
        tmap_c.set_rect_terrain(3, 4, 5, 6, TerrainType.CLIFF_IMPASSABLE)
        tmap_c.set_cell_terrain(4, 5, TerrainType.ROAD)

        planner_c = DynamicPlanner(region_registry=reg_c, terrain_maps={'c_reg': tmap_c}, resource_manager=mgr_c, db=db_c)
        fallback_res = planner_c.plan_next(
            WorldCoord('c_reg', 15.0, 55.0),
            CollectionGoal(target_counts={'stardust': 5}),
            now_ts=100.0,
        )
        scenario_c = {
            'hysteresis_ticks': 10,
            'hysteresis_oscillations': oscillations,
            'unreachable_fallback_passed': bool(
                fallback_res.has_plan
                and fallback_res.selected_target is not None
                and fallback_res.selected_target.node_id == 'runner_up_ok'
                and fallback_res.skipped_unreachable_ids == ['fake_best_trapped']
            ),
            'skipped_unreachable_ids': fallback_res.skipped_unreachable_ids,
        }

    return {
        'seed_stats': extracted['stats'],
        'scenario_a_multi_material': scenario_a,
        'scenario_b_seven_replans': scenario_b,
        'scenario_c_stability_and_fallback': scenario_c,
    }


def main() -> int:
    result = run_p3_benchmark()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
