"""P5-03 单元测试：独立系统运行时装配器、CLI 主入口与控制台遥测/急停桥接。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from console import control as console_control  # noqa: E402
from console import data as console_data  # noqa: E402
from core import AppRuntimeConfig, AutonomousCollectorApp  # noqa: E402
from core.task import TaskState  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6', 'legacy'}


class P503PurityAstTest(unittest.TestCase):
    """AST 门禁：确保 core/ 全包与 start_nav.py 零禁用依赖。"""

    def test_standalone_zero_forbidden_imports(self) -> None:
        targets = list(REPO_ROOT.glob("*.py"))
        for folder in ("core", "console", "tools", "tasks"):
            targets.extend((REPO_ROOT / folder).rglob("*.py"))
        violations = []
        for py_file in targets:
            tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in FORBIDDEN_ROOTS:
                            violations.append((str(py_file.relative_to(REPO_ROOT)), alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in FORBIDDEN_ROOTS:
                        violations.append((str(py_file.relative_to(REPO_ROOT)), node.module))
        self.assertEqual(violations, [], f'存在禁用导入: {violations}')


class AutonomousCollectorAppTest(unittest.TestCase):
    """独立运行时全装配、真实 routes/ 去序种子加载、dry-run 闭环与控制台联动测试。"""

    def test_dry_run_assembly_seed_loading_and_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / 'nav_test.db'
            telemetry_path = tmp / 'telemetry.json'
            inbox_path = tmp / 'inbox.json'
            learned_json = tmp / 'learned_world.json'
            learned_json.write_text(
                json.dumps(
                    {
                        'schema_version': 'learned_world_v1',
                        'region_id': 'wishfield',
                        'resources': [
                            {'node_id': 'lw_sd_1', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': 150.0, 'y': 20.0, 'est_qty': 1, 'confidence': 0.94, 'source': 'video_open_world_pickup'},
                            {'node_id': 'lw_sd_2', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': 165.0, 'y': 20.0, 'est_qty': 1, 'confidence': 0.92, 'source': 'video_open_world_pickup'},
                            {'node_id': 'lw_sc_1', 'material_type': 'starlight_crystal', 'region_id': 'wishfield', 'x': 180.0, 'y': 20.0, 'est_qty': 1, 'confidence': 0.91, 'source': 'video_open_world_pickup'},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )

            cfg = AppRuntimeConfig(
                db_path=db_path,
                map_dir=REPO_ROOT / 'maps' / 'wishfield',
                learned_world_json=learned_json,
                region_id='wishfield',
                telemetry_path=telemetry_path,
                control_inbox_path=inbox_path,
                dry_run=True,
            )
            with AutonomousCollectorApp(cfg) as app:
                self.assertEqual(app.seed_stats.get('regions_count'), 1)
                self.assertEqual(app.seed_stats.get('waypoints_count'), 5)
                self.assertEqual(app.seed_stats.get('loaded_from_learned_json'), 3)
                self.assertEqual(app.seed_stats.get('db_resource_nodes'), 3)

                app.start_collection(target_counts={'stardust': 2})
                snap = None
                for _ in range(15):
                    snap = app.tick(dt_sec=0.1)
                assert snap is not None
                self.assertTrue(telemetry_path.is_file())
                raw = json.loads(telemetry_path.read_text(encoding='utf-8'))
                self.assertEqual(raw['schema_version'], 'nav_runtime_v1')
                self.assertTrue(raw['dry_run'])
                self.assertEqual(raw['target_counts'], {'stardust': 2})
                self.assertIn(raw['state'], {s.value for s in TaskState})
                self.assertEqual(raw['seed_stats']['db_resource_nodes'], 3)

            # 关闭后键鼠零粘滞，临时库文件仅在 tmpdir 内
            self.assertEqual(app.safe_input.keyboard.tracker.pressed_keys, set())

    def test_console_telemetry_and_emergency_stop_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            telemetry_path = tmp / 'nav_telemetry.json'
            inbox_path = tmp / 'nav_inbox.json'

            # 1. 遥测文件不存在时返回默认 IDLE，不破坏既有 dashboard 字段
            default_payload = console_data.build_dashboard_payload(telemetry_path=telemetry_path)
            self.assertIn('autonomous_nav', default_payload)
            self.assertIn('observed_at', default_payload)
            self.assertIn('v3_status', default_payload)
            self.assertFalse(default_payload['autonomous_nav']['available'])
            self.assertEqual(default_payload['autonomous_nav']['state'], 'IDLE')

            learned_json = tmp / 'learned_bridge.json'
            learned_json.write_text(
                json.dumps(
                    {
                        'schema_version': 'learned_world_v1',
                        'region_id': 'wishfield',
                        'resources': [
                            {'node_id': 'lb_1', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': 180.0, 'y': 20.0, 'est_qty': 1, 'confidence': 0.94, 'source': 'video_open_world_pickup'},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            cfg = AppRuntimeConfig(
                db_path=tmp / 'nav_bridge.db',
                map_dir=REPO_ROOT / 'maps' / 'wishfield',
                learned_world_json=learned_json,
                region_id='wishfield',
                telemetry_path=telemetry_path,
                control_inbox_path=inbox_path,
                dry_run=True,
            )
            with AutonomousCollectorApp(cfg) as app:
                # 2. 通过 console.control.nav_start 下发启动指令并在 tick 中消费
                ok_s, _, cmd_s = console_control.nav_start({'stardust': 3}, inbox_path=inbox_path)
                self.assertTrue(ok_s)
                self.assertEqual(cmd_s['action'], 'nav_start')

                for _ in range(12):
                    snap = app.tick(dt_sec=0.1)
                    if snap.state == TaskState.NAVIGATING and app.safe_input.keyboard.tracker.pressed_keys:
                        break

                live_payload = console_data.build_dashboard_payload(telemetry_path=telemetry_path)
                nav_view = live_payload['autonomous_nav']
                self.assertTrue(nav_view['available'])
                self.assertEqual(nav_view['target_counts'], {'stardust': 3})
                self.assertFalse(nav_view['safety']['is_stopped'])

                # 3. 通过 console.control.nav_emergency_stop 下发物理级急停指令
                ok_e, _, cmd_e = console_control.nav_emergency_stop(
                    reason='WEB_PANEL_ESTOP', inbox_path=inbox_path
                )
                self.assertTrue(ok_e)
                self.assertEqual(cmd_e['action'], 'nav_emergency_stop')

                abort_snap = app.tick(dt_sec=0.1)
                self.assertEqual(abort_snap.state, TaskState.ABORTED_SAFE)
                self.assertTrue(app.safety_guard.is_stopped)
                self.assertEqual(app.safety_guard.stop_reason, 'WEB_PANEL_ESTOP')
                self.assertEqual(app.safe_input.keyboard.tracker.pressed_keys, set())

                # 4. 控制台数据层实时读到 ABORTED_SAFE 与急停锁定态
                after_nav = console_data.autonomous_nav_status(telemetry_path=telemetry_path)
                self.assertEqual(after_nav['state'], 'ABORTED_SAFE')
                self.assertTrue(after_nav['safety']['is_stopped'])
                self.assertEqual(after_nav['safety']['stop_reason'], 'WEB_PANEL_ESTOP')


class StartNavCliTest(unittest.TestCase):
    """独立命令行入口 start_nav.py 离线干跑冒烟测试。"""

    def test_cli_dry_run_exits_zero_and_prints_telemetry_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            learned_json = Path(tmpdir) / 'cli_seed.json'
            learned_json.write_text(
                json.dumps(
                    {
                        'schema_version': 'learned_world_v1',
                        'region_id': 'wishfield',
                        'resources': [
                            {'node_id': 'cli_1', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': 150.0, 'y': 20.0, 'est_qty': 1, 'confidence': 0.94, 'source': 'video_open_world_pickup'},
                            {'node_id': 'cli_2', 'material_type': 'stardust', 'region_id': 'wishfield', 'x': 168.0, 'y': 20.0, 'est_qty': 1, 'confidence': 0.92, 'source': 'video_open_world_pickup'},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / 'start_nav.py'),
                    '--dry-run',
                    '--goal',
                    'stardust=2',
                    '--max-ticks',
                    '10',
                    '--learned-json',
                    str(learned_json),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f'CLI 异常退出: stderr={proc.stderr}')
            payload = json.loads(proc.stdout)
            self.assertTrue(payload['dry_run'])
            self.assertEqual(payload['target_counts'], {'stardust': 2})
            self.assertEqual(payload['seed_stats']['regions_count'], 1)
            self.assertEqual(payload['seed_stats']['waypoints_count'], 5)
            self.assertEqual(payload['seed_stats']['db_resource_nodes'], 2)
            self.assertIn(payload['state'], {s.value for s in TaskState})


if __name__ == '__main__':
    unittest.main()
