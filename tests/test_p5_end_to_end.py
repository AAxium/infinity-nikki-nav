"""P5-04 端到端收官验收测试：全仓库重构代码 AST 零依赖终检与全链路基准门禁。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.eval_p5_end_to_end import run_p5_end_to_end_benchmark  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}
REFACTORED_TOOL_FILES = (
    'start_nav.py',
    'tools/eval_p1_vision.py',
    'tools/migrate_legacy_routes.py',
    'tools/eval_p3_planner.py',
    'tools/eval_p4_movement.py',
    'tools/eval_p5_end_to_end.py',
)


class P5FinalPurityAstTest(unittest.TestCase):
    """全仓库新架构（core/ + start_nav.py + P1–P5 独立工具）AST 零禁用依赖终检。"""

    def test_all_refactored_code_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py')))
        for rel in REFACTORED_TOOL_FILES:
            p = REPO_ROOT / rel
            self.assertTrue(p.is_file(), f'缺少独立架构文件: {rel}')
            targets.append(p)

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
        self.assertEqual(violations, [], f'新独立架构存在禁用导入: {violations}')


class P5EndToEndAcceptanceTest(unittest.TestCase):
    """P5 端到端全链路仿真基准门禁与工作区零残留校验。"""

    def test_p5_end_to_end_benchmark_gates_and_zero_workspace_pollution(self) -> None:
        before_dbs = set(REPO_ROOT.glob('*.db')) | set((REPO_ROOT / 'data').glob('*.db') if (REPO_ROOT / 'data').exists() else [])
        with tempfile.TemporaryDirectory() as tmpdir:
            fixture_dir = Path(tmpdir) / 'p5_e2e_fixture'
            fixture_dir.mkdir(parents=True, exist_ok=True)
            wishfield = REPO_ROOT / 'maps' / 'wishfield'
            for fname in ('_manifest.json', '_stations.json', '_map-frame.png'):
                shutil.copy2(wishfield / fname, fixture_dir / fname)
            legs = [
                {'action': 'collect', 'at': [145.0, 20.0], 'label': '微尘', 'hint': ''},
                {'action': 'collect', 'at': [162.0, 20.0], 'label': '微尘', 'hint': ''},
                {'action': 'collect', 'at': [178.0, 20.0], 'label': '微尘', 'hint': ''},
                {'action': 'collect', 'at': [194.0, 20.0], 'label': '微尘', 'hint': ''},
                {'action': 'collect', 'at': [210.0, 20.0], 'label': '微尘', 'hint': ''},
                {'action': 'collect', 'at': [226.0, 20.0], 'label': '微尘', 'hint': ''},
                {'action': 'collect', 'at': [170.0, 32.0], 'label': '星之魄', 'hint': ''},
                {'action': 'collect', 'at': [200.0, 32.0], 'label': '星之魄', 'hint': ''},
                {'action': 'collect', 'at': [230.0, 32.0], 'label': '星之魄', 'hint': ''},
            ]
            (fixture_dir / 'P1.json').write_text(
                json.dumps({'region': 'wishfield', 'status': 'calibrated', 'legs': legs}, ensure_ascii=False),
                encoding='utf-8',
            )
            result = run_p5_end_to_end_benchmark(fixture_dir)
        after_dbs = set(REPO_ROOT.glob('*.db')) | set((REPO_ROOT / 'data').glob('*.db') if (REPO_ROOT / 'data').exists() else [])

        self.assertEqual(before_dbs, after_dbs, '基准运行不得在工作区残留 .db 文件')
        self.assertFalse(result['live_game_verified'], '离线仿真必须明确标记 live_game_verified=False')

        sa = result['scenario_a']
        sb = result['scenario_b']
        summary = result['summary']

        self.assertEqual(sa['final_state'], 'COMPLETED')
        self.assertEqual(sa['collected_counts'], sa['target_counts'])
        self.assertGreaterEqual(sa['collection_success_rate_pct'], 95.0)
        self.assertGreaterEqual(sa['depleted_fallbacks'], 1)
        self.assertGreaterEqual(sa['discovered_nodes_count'], 1)
        self.assertGreaterEqual(sa['replan_count'], 2)
        self.assertEqual(sa['db_confirmed_logs'], 6)
        self.assertEqual(sa['sticky_keys_remaining'], 0)

        self.assertEqual(sb['estop_key_release_rate_pct'], 100.0)
        self.assertTrue(sb['exhausted_cooldown_aborted_safe'])
        self.assertEqual(sb['exhausted_exit_reason'], 'NO_REACHABLE_TARGETS')
        self.assertTrue(summary['all_gates_passed'])


if __name__ == '__main__':
    unittest.main()
