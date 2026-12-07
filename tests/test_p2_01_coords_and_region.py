"""P2-01 单元测试：多模式双向坐标变换引擎、多区域地图注册中心与 routes/_manifest.json 适配。

覆盖：
  1. AST 纯度检查：core/ 下全部 .py 文件对 ok / pynput / PySide6 / shiboken6 导入数为 0。
  2. CoordinateTransform 线性模式与带旋转 2×3 仿射模式正逆变换往返误差 < 1e-6 px、
     批量向量化转换一致性、跨区域距离异常拦截、奇异矩阵拒绝与 JSON 序列化一致。
  3. WorldBounds (contains/clamp)、RegionDescriptor (to_region_map/JSON) 与 RegionRegistry
     多区域注册、激活切换、坐标归属查询、JSON 导出加载及 routes/_manifest.json 真实只读适配。
"""
from __future__ import annotations

import ast
import math
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.contracts import RegionMap, WorldCoord  # noqa: E402
from core.mapping import (  # noqa: E402
    CoordinateTransform,
    RegionDescriptor,
    RegionRegistry,
    WorldBounds,
    world_distance,
)


class P201PurityAstTest(unittest.TestCase):
    """AST 零依赖守卫：core/ 全部文件对 ok / pynput / PySide6 / shiboken6 导入数为 0。"""

    FORBIDDEN = {'ok', 'pynput', 'PySide6', 'shiboken6'}

    def test_core_zero_forbidden_imports(self):
        py_files = sorted((ROOT / 'core').rglob('*.py'))
        self.assertGreaterEqual(len(py_files), 14)
        violations = []
        for path in py_files:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in self.FORBIDDEN:
                            violations.append((str(path.relative_to(ROOT)), node.lineno, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in self.FORBIDDEN:
                        violations.append((str(path.relative_to(ROOT)), node.lineno, node.module))
        self.assertEqual([], violations, f'发现禁止依赖: {violations}')


class CoordinateTransformTest(unittest.TestCase):
    """线性与 2×3 仿射模式正逆变换闭环精度、批量转换与跨区域保护测试。"""

    def test_linear_roundtrip_and_batch_consistency(self):
        tf = CoordinateTransform.from_linear(scale_x=0.75, scale_y=1.25, offset_x=-537.0, offset_y=-373.0)
        pts = np.array([[0.0, 0.0], [537.0, 373.0], [959.5, 494.25], [123.456, 234.567]], dtype=np.float64)

        max_err = 0.0
        single_w = []
        for x, y in pts:
            wc = tf.pixel_to_world(x, y, region_id='star_sea')
            single_w.append([wc.x, wc.y])
            rx, ry = tf.world_to_pixel(wc)
            max_err = max(max_err, math.hypot(rx - x, ry - y))

        self.assertLess(max_err, 1e-6)
        self.assertAlmostEqual(math.sqrt(0.75 * 1.25), tf.world_units_per_pixel, places=9)
        self.assertAlmostEqual(tf.world_units_per_pixel, tf.meters_per_pixel, places=9)

        # 批量向量化与单点严格一致
        batch_w = tf.batch_pixel_to_world(pts)
        np.testing.assert_allclose(batch_w, np.array(single_w), atol=1e-12)
        batch_px = tf.batch_world_to_pixel(batch_w)
        np.testing.assert_allclose(batch_px, pts, atol=1e-12)

        # JSON 序列化往返一致
        tf2 = CoordinateTransform.from_dict(tf.to_dict())
        np.testing.assert_allclose(tf2.batch_pixel_to_world(pts), batch_w, atol=1e-12)

    def test_affine_with_rotation_roundtrip_under_1e6(self):
        theta = math.radians(27.5)
        c, s = math.cos(theta), math.sin(theta)
        # 带旋转与非均匀缩放的 2×3 仿射矩阵
        M = np.array([
            [1.30 * c, -0.85 * s, -412.5],
            [1.30 * s,  0.85 * c,  218.25],
        ], dtype=np.float64)
        tf = CoordinateTransform.from_affine(M)

        rng = np.random.default_rng(123)
        pts = rng.uniform(0.0, 1000.0, size=(50, 2))
        max_err = 0.0
        for x, y in pts:
            wc = tf.pixel_to_world(x, y, region_id='wishfield')
            rx, ry = tf.world_to_pixel(wc)
            max_err = max(max_err, math.hypot(rx - x, ry - y))
        self.assertLess(max_err, 1e-6)

        # 批量往返
        bw = tf.batch_pixel_to_world(pts)
        bpx = tf.batch_world_to_pixel(bw)
        self.assertLess(float(np.max(np.linalg.norm(bpx - pts, axis=1))), 1e-6)

        # JSON 往返
        tf2 = CoordinateTransform.from_dict(tf.to_dict())
        np.testing.assert_allclose(tf2.m_px_to_world, tf.m_px_to_world, atol=1e-12)

    def test_cross_region_distance_raises_and_singular_matrix_rejected(self):
        a = WorldCoord(region_id='star_sea', x=0.0, y=0.0)
        b = WorldCoord(region_id='star_sea', x=3.0, y=4.0)
        c = WorldCoord(region_id='florawish', x=3.0, y=4.0)
        self.assertAlmostEqual(5.0, world_distance(a, b), places=9)
        with self.assertRaises(ValueError):
            world_distance(a, c)
        with self.assertRaises(ValueError):
            CoordinateTransform.from_affine([[1.0, 2.0, 0.0], [2.0, 4.0, 0.0]])


class RegionRegistryTest(unittest.TestCase):
    """多区域注册、边界校验、JSON 持久化与 routes/_manifest.json 适配测试。"""

    def test_multi_region_registry_bounds_and_json_roundtrip(self):
        tf1 = CoordinateTransform.from_origin_offset((500.0, 300.0), world_per_px=1.0)
        r1 = RegionDescriptor(
            region_id='star_sea',
            name='星海',
            base_map_path='routes/_map-frame.png',
            image_size=(960, 495),
            bounds=WorldBounds.from_image_transform((960, 495), tf1),
            transform=tf1,
            minimap_scale=1.0,
        )
        tf2 = CoordinateTransform.from_linear(scale_x=2.0, scale_y=2.0, offset_x=1000.0, offset_y=1000.0)
        r2 = RegionDescriptor(
            region_id='florawish',
            name='花愿镇',
            base_map_path='data/maps/florawish.png',
            image_size=(1024, 1024),
            bounds=WorldBounds.from_image_transform((1024, 1024), tf2),
            transform=tf2,
            minimap_scale=1.25,
        )

        # WorldBounds contains & clamp
        inside = WorldCoord('star_sea', 0.0, 0.0)
        outside = WorldCoord('star_sea', 9999.0, -9999.0)
        self.assertTrue(r1.bounds.contains(inside))
        self.assertFalse(r1.bounds.contains(outside))
        clamped = r1.bounds.clamp(outside)
        self.assertTrue(r1.bounds.contains(clamped))
        self.assertEqual('star_sea', clamped.region_id)

        # RegionMap 契约转换
        rmap = r1.to_region_map()
        self.assertIsInstance(rmap, RegionMap)
        self.assertEqual('star_sea', rmap.region_id)
        self.assertEqual(960, rmap.width)

        # 注册与切换
        reg = RegionRegistry()
        reg.register_region(r1)
        reg.register_region(r2)
        self.assertEqual('star_sea', reg.active_region_id)
        self.assertEqual(2, len(reg.list_regions()))
        reg.set_active_region('florawish')
        self.assertEqual('florawish', reg.active_region_id)
        self.assertEqual('florawish', reg.find_region_for_coord(WorldCoord('florawish', 1500.0, 1500.0)).region_id)

        # JSON 导出再加载一致性
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'regions.json'
            reg.save_to_json(cfg_path)
            loaded = RegionRegistry.load_from_json(cfg_path)
            self.assertEqual('florawish', loaded.active_region_id)
            self.assertEqual(2, len(loaded.list_regions()))
            self.assertEqual(r1.to_dict(), loaded.get_region('star_sea').to_dict())
            self.assertEqual(r2.to_dict(), loaded.get_region('florawish').to_dict())

    def test_from_legacy_manifest_adapts_real_routes_manifest_without_fixed_waypoints(self):
        manifest_path = ROOT / 'routes' / '_manifest.json'
        self.assertTrue(manifest_path.is_file())
        desc = RegionRegistry.from_legacy_manifest(manifest_path, region_id='wishfield')
        self.assertEqual('wishfield', desc.region_id)
        self.assertTrue(Path(desc.base_map_path).is_file())
        self.assertEqual((960, 495), desc.image_size)
        self.assertTrue(desc.calibrated)

        # 验证星海参考原点 (537, 373) -> 世界坐标 (0, 0)
        origin_w = desc.transform.pixel_to_world(537.0, 373.0, region_id='wishfield')
        self.assertAlmostEqual(0.0, origin_w.x, places=9)
        self.assertAlmostEqual(0.0, origin_w.y, places=9)
        self.assertTrue(desc.bounds.contains(origin_w))

        # 确认不包含任何固定路线航点列表
        self.assertNotIn('waypoints', desc.metadata)
        self.assertNotIn('routes', desc.metadata)
        self.assertIn('无界枢纽', desc.metadata.get('subregions', []))


if __name__ == '__main__':
    unittest.main(verbosity=2)
