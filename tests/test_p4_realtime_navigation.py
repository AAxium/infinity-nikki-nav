"""P4 阶段端到端验收测试：AST 零依赖门禁 + 闭环导航仿真基准阈值断言（零物理输入）。"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

from tools.eval_p4_movement import run_p4_benchmark

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class P4EndToEndAcceptanceTest(unittest.TestCase):
    """P4 阶段端到端验收测试（AST 纯度 + 闭环导航到达率/脱困/限流开图/安全熔断门禁）。"""

    def test_core_and_eval_p4_zero_forbidden_imports(self) -> None:
        targets = sorted((REPO_ROOT / 'core').rglob('*.py'))
        targets.append(REPO_ROOT / 'tools' / 'eval_p4_movement.py')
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

    def test_p4_benchmark_meets_all_acceptance_gates_and_leaves_no_db(self) -> None:
        existing_dbs = set(REPO_ROOT.glob('*.db'))
        data_dir = REPO_ROOT / 'data'
        existing_data_dbs = set(data_dir.glob('*.db')) if data_dir.exists() else set()

        report = run_p4_benchmark(REPO_ROOT / 'routes')
        s = report['summary']
        b = report['scenario_b_unstuck_and_off_route']
        c = report['scenario_c_lost_and_estop_safety']

        # 门禁断言
        self.assertGreaterEqual(s['arrival_rate'], 95.0)
        self.assertEqual(s['exception_recovery_rate'], 100.0)
        self.assertEqual(s['safety_release_rate'], 100.0)
        self.assertLessEqual(s['map_opens_in_cooldown'], 1)
        self.assertTrue(b['stuck_tier4_detour_arrived'])
        self.assertTrue(b['off_route_replan_arrived'])
        self.assertTrue(c['lost_all_keys_released'])
        self.assertTrue(c['estop_all_keys_released'])
        self.assertTrue(c['blocked_after_estop'])

        # 严禁在工作区留下任何临时 .db 文件
        after_dbs = set(REPO_ROOT.glob('*.db'))
        after_data_dbs = set(data_dir.glob('*.db')) if data_dir.exists() else set()
        self.assertEqual(after_dbs, existing_dbs)
        self.assertEqual(after_data_dbs, existing_data_dbs)


if __name__ == '__main__':
    unittest.main()
