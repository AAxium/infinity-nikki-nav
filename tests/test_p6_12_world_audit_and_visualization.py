"""P6-12 学习点位叠图可视化、四类异常体检与带自动备份安全清洗单元测试。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import cv2
import numpy as np

from core.contracts import ResourceNode, WorldCoord
from core.resource import ResourceManager
from core.storage import NavDatabase
from tools.visualize_learned_world import (
    AuditConfig,
    audit_region_nodes,
    load_region_manifest_and_image,
    run_world_audit,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_IMPORTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_textured_map(size: int = 256) -> np.ndarray:
    """构造上半部高纹理陆地、右下角纯色平缓水面（用于 low_texture_surface 测试）的合成底图。"""
    rng = np.random.default_rng(42)
    img = rng.integers(50, 210, size=(size, size, 3), dtype=np.uint8)
    # 右下角 (x in [180..250], y in [180..250]) 置为纯色低方差水面
    img[180:250, 180:250] = (170, 130, 70)
    return img


class TestP612WorldAuditAndVisualization(unittest.TestCase):
    """P6-12 叠图投影、四类异常检出、dry-run 零写库与 apply-prune 先备份再清洗测试。"""

    def test_ast_zero_forbidden_dependencies(self) -> None:
        target = REPO_ROOT / 'tools' / 'visualize_learned_world.py'
        tree = ast.parse(target.read_text(encoding='utf-8'), filename=str(target))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split('.')[0])
        self.assertEqual(found & FORBIDDEN_IMPORTS, set(), f'发现禁用依赖: {found & FORBIDDEN_IMPORTS}')

    def test_projection_and_four_anomaly_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            maps_root = tmp / 'maps'
            reg_dir = maps_root / 'test_region'
            reg_dir.mkdir(parents=True)

            base_img = _make_textured_map(256)
            ok, enc = cv2.imencode('.png', base_img)
            self.assertTrue(ok)
            enc.tofile(str(reg_dir / '_map-frame.png'))
            (reg_dir / '_manifest.json').write_text(
                json.dumps(
                    {
                        'region_id': 'test_region',
                        'width': 256,
                        'height': 256,
                        'world_width': 256,
                        'world_height': 256,
                        'origin': [128.0, 128.0],
                    }
                ),
                encoding='utf-8',
            )

            transform, img_bgr, _ = load_region_manifest_and_image(maps_root, 'test_region')
            # ROAD 走廊集中在 (-40, -40) 附近
            road_pts = [(-40.0, -40.0), (-30.0, -40.0), (-20.0, -40.0)]
            nodes = [
                # 1. 正常高置信多次观测点（投影 px=88, py=88）
                {'node_id': 'test_region:starlight_pursuit:aaaa1111', 'x': -40.0, 'y': -40.0, 'observations': 4, 'confidence': 0.92},
                # 2. 疑似重复点（距 aaaa1111 仅 2.0 < 4.5）
                {'node_id': 'test_region:starlight_pursuit:bbbb2222', 'x': -38.0, 'y': -40.0, 'observations': 1, 'confidence': 0.88},
                # 3. 越界点（投影 px=254 >= 256*0.98）
                {'node_id': 'test_region:starlight_pursuit:cccc3333', 'x': 126.0, 'y': 0.0, 'observations': 3, 'confidence': 0.90},
                # 4. 孤立点 + 低纹理水面（投影 px=215, py=215 位于纯色水面，且距 ROAD > 25, obs=1）
                {'node_id': 'test_region:starlight_pursuit:dddd4444', 'x': 87.0, 'y': 87.0, 'observations': 1, 'confidence': 0.88},
            ]

            res = audit_region_nodes(
                region_id='test_region',
                nodes=nodes,
                transform=transform,
                base_bgr=img_bgr,
                road_points=road_pts,
                config=AuditConfig(),
            )
            by_id = {n['node_id']: n for n in res['nodes']}

            # 验证精确世界->像素投影
            self.assertAlmostEqual(by_id['test_region:starlight_pursuit:aaaa1111']['px'], 88.0, places=2)
            self.assertAlmostEqual(by_id['test_region:starlight_pursuit:aaaa1111']['py'], 88.0, places=2)

            # 验证四类异常均被准确检出
            self.assertIn('near_duplicate', by_id['test_region:starlight_pursuit:aaaa1111']['flags'])
            self.assertIn('near_duplicate', by_id['test_region:starlight_pursuit:bbbb2222']['flags'])
            self.assertIn('out_of_bounds', by_id['test_region:starlight_pursuit:cccc3333']['flags'])
            self.assertIn('isolated_from_road', by_id['test_region:starlight_pursuit:dddd4444']['flags'])
            self.assertIn('low_texture_surface', by_id['test_region:starlight_pursuit:dddd4444']['flags'])
            self.assertEqual(res['summary']['out_of_bounds'], 1)
            self.assertEqual(res['summary']['isolated_from_road'], 1)
            self.assertEqual(res['summary']['near_duplicate'], 2)
            self.assertEqual(res['summary']['low_texture_surface'], 1)

    def test_dry_run_no_write_and_apply_prune_backup_and_sync(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            maps_root = tmp / 'maps'
            reg_dir = maps_root / 'stoneville'
            reg_dir.mkdir(parents=True)
            out_dir = tmp / 'audit_out'
            db_path = tmp / 'nav.db'
            json_path = tmp / 'learned_world.json'

            base_img = _make_textured_map(256)
            ok, enc = cv2.imencode('.png', base_img)
            self.assertTrue(ok)
            enc.tofile(str(reg_dir / '_map-frame.png'))
            (reg_dir / '_manifest.json').write_text(
                json.dumps(
                    {
                        'region_id': 'stoneville',
                        'width': 256,
                        'height': 256,
                        'world_width': 256,
                        'world_height': 256,
                        'origin': [128.0, 128.0],
                    }
                ),
                encoding='utf-8',
            )

            # 写入 3 个节点：2 个正常邻近高观测点 + 1 个越界孤立假点
            db = NavDatabase(db_path)
            try:
                rm = ResourceManager(db)
                rm.upsert_node(
                    ResourceNode(
                        node_id='stoneville:starlight_pursuit:good1111',
                        material_type='starlight_pursuit',
                        coord=WorldCoord('stoneville', -20.0, -20.0),
                        est_qty=1,
                        confidence=0.92,
                    ),
                    now_ts=1.0,
                )
                rm.upsert_node(
                    ResourceNode(
                        node_id='stoneville:starlight_pursuit:good2222',
                        material_type='starlight_pursuit',
                        coord=WorldCoord('stoneville', -10.0, -20.0),
                        est_qty=1,
                        confidence=0.91,
                    ),
                    now_ts=1.0,
                )
                rm.upsert_node(
                    ResourceNode(
                        node_id='stoneville:starlight_pursuit:bad9999',
                        material_type='starlight_pursuit',
                        coord=WorldCoord('stoneville', 140.0, 140.0),
                        est_qty=1,
                        confidence=0.88,
                    ),
                    now_ts=1.0,
                )
            finally:
                db.close()

            # 1. --prune-dry-run（apply_prune=False）：生成叠图与报告，但零写库、零备份
            dry_report = run_world_audit(
                db_path=db_path,
                json_path=json_path,
                maps_root=maps_root,
                out_dir=out_dir,
                apply_prune=False,
            )
            self.assertEqual(dry_report['mode'], 'prune_dry_run')
            self.assertFalse(dry_report['prune_result']['applied'])
            self.assertEqual(dry_report['totals']['total_nodes'], 3)
            self.assertEqual(dry_report['totals']['out_of_bounds'], 1)
            self.assertTrue((out_dir / 'stoneville_overlay.png').is_file())
            self.assertTrue((out_dir / 'overview_6regions.png').is_file())
            self.assertTrue((out_dir / 'audit_report.json').is_file())
            self.assertEqual(list(out_dir.glob('nav.db.bak.*')), [])

            conn = sqlite3.connect(str(db_path))
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM resource_nodes').fetchone()[0], 3)
            conn.close()

            # 2. --apply-prune（apply_prune=True）：先备份，再删除假点并同步 learned_world.json
            prune_report = run_world_audit(
                db_path=db_path,
                json_path=json_path,
                maps_root=maps_root,
                out_dir=out_dir,
                apply_prune=True,
                export_json_path=json_path,
            )
            self.assertTrue(prune_report['prune_result']['applied'])
            backup_file = Path(prune_report['prune_result']['backup_path'])
            self.assertTrue(backup_file.is_file())
            self.assertEqual(prune_report['prune_result']['removed_count'], 1)
            self.assertEqual(prune_report['prune_result']['remaining_count'], 2)

            # 备份库保留完整 3 条，主库与导出 JSON 同步为 2 条
            bconn = sqlite3.connect(str(backup_file))
            self.assertEqual(bconn.execute('SELECT COUNT(*) FROM resource_nodes').fetchone()[0], 3)
            bconn.close()

            mconn = sqlite3.connect(str(db_path))
            self.assertEqual(mconn.execute('SELECT COUNT(*) FROM resource_nodes').fetchone()[0], 2)
            mconn.close()

            synced = json.loads(json_path.read_text(encoding='utf-8'))
            self.assertEqual(len(synced['resources']), 2)


if __name__ == '__main__':
    unittest.main()
