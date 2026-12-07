"""P3 阶段端到端验收测试：AST 零依赖门禁 + 离线规划仿真基准阈值断言。"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

from tools.eval_p3_planner import run_p3_benchmark

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class P3EndToEndAcceptanceTest(unittest.TestCase):
    """P3 阶段端到端验收测试（AST 纯度 + 基准性能与 7 类重规划门禁）。"""

    def test_core_and_eval_p3_zero_forbidden_imports(self) -> None:
        targets = sorted((REPO_ROOT / 'core').rglob('*.py'))
        targets.append(REPO_ROOT / 'tools' / 'eval_p3_planner.py')
        violations = []
        for py_file in targets:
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
        self.assertEqual(violations, [], f'发现禁用依赖: {violations}')

    def test_p3_benchmark_meets_all_acceptance_gates_and_leaves_no_db(self) -> None:
        existing_dbs = set(REPO_ROOT.glob('*.db'))
        data_dir = REPO_ROOT / 'data'
        existing_data_dbs = set(data_dir.glob('*.db')) if data_dir.exists() else set()

        report = run_p3_benchmark(REPO_ROOT / 'routes')
        a = report['scenario_a_multi_material']
        b = report['scenario_b_seven_replans']
        c = report['scenario_c_stability_and_fallback']

        # 场景 A 门禁：配额达标、L1+L2 平均耗时 < 25ms、存在有效产出效率与传送加速
        self.assertTrue(a['goal_completed'])
        self.assertGreater(a['plans_executed'], 0)
        self.assertLess(a['mean_planning_ms'], 25.0)
        self.assertGreater(a['mean_resource_efficiency_per_sec'], 0.0)
        self.assertGreaterEqual(a['teleport_triggers'], 1)
        self.assertGreater(a['avg_teleport_time_saving_ratio'], 0.0)

        # 场景 B 门禁：全部 7 类动态重规划事件响应准确率 100.0%
        self.assertEqual(b['events_tested'], 7)
        self.assertEqual(b['events_passed'], 7)
        self.assertEqual(b['replan_accuracy'], 100.0)
        self.assertEqual(b['audit_replan_events_logged'], 7)

        # 场景 C 门禁：滞回零震荡 + 不可达假最优自动顺位降级
        self.assertEqual(c['hysteresis_oscillations'], 0)
        self.assertTrue(c['unreachable_fallback_passed'])

        # 严禁在工作区留下临时 .db 文件
        after_dbs = set(REPO_ROOT.glob('*.db'))
        after_data_dbs = set(data_dir.glob('*.db')) if data_dir.exists() else set()
        self.assertEqual(after_dbs, existing_dbs)
        self.assertEqual(after_data_dbs, existing_data_dbs)


if __name__ == '__main__':
    unittest.main()
