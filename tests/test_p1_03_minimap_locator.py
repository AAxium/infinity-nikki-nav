"""P1-03 单元测试：仿射运动校验器 + 两阶段小地图连续帧定位器（Tracking / Re-sync / 门控 / 滤波）。

覆盖：
  1. AST 纯度测试：core/ 下全部 .py 文件对 ok / pynput / PySide6 / shiboken6 导入数为 0。
  2. MinimapMotionEstimator 仿射平移精度与异常位移门控测试。
  3. 基于 routes/_map-frame.png 的 50 帧合成连续轨迹（直线 + 90° 转弯 + 变速移动 + UI 边框 + 旋转箭头 + 噪声）：
     验证首帧全局 Re-sync 锁定、后续全程 Tracking、平均误差 < 3.0 px、最大误差 < 8.0 px、Tracking 耗时 < 15 ms。
  4. 异常跳变与 3 帧遮挡拦截测试：验证异常帧不污染滤波轨迹，遮挡结束后自动恢复跟踪。
  5. 实机截图（tests/images/world.png）端到端串联冒烟测试与 Tracking 单帧耗时验证。
"""
from __future__ import annotations

import ast
import math
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch as patched

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.contracts import ConfidenceLevel, NORM_HEIGHT, NORM_WIDTH  # noqa: E402
from core.vision import (  # noqa: E402
    HeadingEstimator,
    LocatorConfig,
    MapCoordinateTransform,
    MinimapConfig,
    MinimapLocator,
    MinimapMotionEstimator,
    MinimapPreprocessor,
)


def _render_minimap_on_frame(
    map_bgr: np.ndarray,
    map_px: float,
    map_py: float,
    heading_deg: float,
    center: tuple[float, float] = (90.0, 60.0),
    radius: int = 53,
    noise_std: float = 2.0,
    seed: int = 0,
) -> np.ndarray:
    """从底图 (map_px, map_py) 处裁取 2R×2R 纹理贴到 960x540 画面左上角，叠加 UI 边框与旋转箭头。"""
    rng = np.random.default_rng(seed)
    frame = np.full((NORM_HEIGHT, NORM_WIDTH, 3), 40, dtype=np.uint8)
    size = 2 * radius
    cx, cy = int(round(center[0])), int(round(center[1]))

    # 用仿射子像素采样从底图截取以 (map_px, map_py) 为中心的 2R×2R 区域
    M = np.array(
        [[1.0, 0.0, (radius - 0.5) - float(map_px)],
         [0.0, 1.0, (radius - 0.5) - float(map_py)]],
        dtype=np.float32,
    )
    patch_bgr = cv2.warpAffine(
        map_bgr, M, (size, size), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
    )
    if noise_std > 0:
        noise = rng.normal(0.0, noise_std, size=patch_bgr.shape)
        patch_bgr = np.clip(patch_bgr.astype(np.float32) + noise, 0, 255).astype(np.uint8)

    # 仅粘贴圆形小地图区域，并叠加上真实感外环 UI 边框
    yy, xx = np.ogrid[:size, :size]
    in_circle = (xx - (radius - 0.5)) ** 2 + (yy - (radius - 0.5)) ** 2 <= radius ** 2
    x0, y0 = cx - radius, cy - radius
    roi = frame[y0:y0 + size, x0:x0 + size]
    roi[in_circle] = patch_bgr[in_circle]
    cv2.circle(frame, (cx, cy), radius, (215, 200, 175), thickness=4)

    # 叠加旋转青白色玩家箭头
    rad = math.radians(heading_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    px, py = -uy, ux
    arrow = np.array([
        (cx + ux * 9.5, cy + uy * 9.5),
        (cx - ux * 5.5 + px * 4.8, cy - uy * 5.5 + py * 4.8),
        (cx - ux * 1.8, cy - uy * 1.8),
        (cx - ux * 5.5 - px * 4.8, cy - uy * 5.5 - py * 4.8),
    ], dtype=np.float64)
    cv2.fillPoly(frame, [np.round(arrow).astype(np.int32)], (245, 235, 130))
    return frame


def _build_50_frame_trajectory() -> list[tuple[float, float, float]]:
    """构造 50 帧连续轨迹：(px, py, heading_deg)，含直线、90°转弯与变速行进。"""
    pts: list[tuple[float, float, float]] = []
    # 起点位于 routes/_map-frame.png 纹理丰富区 (420, 240)
    x, y = 420.0, 240.0
    # 1. 直线向东匀速（20 帧，每帧 +3.0 px）
    for _ in range(20):
        pts.append((x, y, 0.0))
        x += 3.0
    # 2. 90° 转弯向北加速（15 帧，每帧 -2.0 ~ -4.5 px）
    for i in range(15):
        pts.append((x, y, 90.0))
        y -= (2.0 + 0.18 * i)
    # 3. 再转弯向西减速（15 帧，每帧 -4.0 ~ -1.5 px）
    for i in range(15):
        pts.append((x, y, -180.0))
        x -= max(1.5, 4.0 - 0.18 * i)
    return pts


class CoreFullPurityAstTest(unittest.TestCase):
    """AST 全局纯度守卫：core/ 下全部文件对 ok / pynput / PySide6 / shiboken6 导入数为 0。"""

    FORBIDDEN = {'ok', 'pynput', 'PySide6', 'shiboken6'}

    def test_core_zero_forbidden_imports(self):
        py_files = sorted((ROOT / 'core').rglob('*.py'))
        self.assertGreaterEqual(len(py_files), 10)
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


class MinimapMotionEstimatorTest(unittest.TestCase):
    """仿射运动估计精度与异常位移门控测试。"""

    def test_recovers_translation_and_flags_inconsistent_jump(self):
        map_bgr = cv2.imread(str(ROOT / 'routes' / '_map-frame.png'))
        self.assertIsNotNone(map_bgr)
        pre = MinimapPreprocessor()
        p1 = pre.preprocess(_render_minimap_on_frame(map_bgr, 430.0, 240.0, 0.0, noise_std=0.0))
        p2 = pre.preprocess(_render_minimap_on_frame(map_bgr, 435.0, 237.0, 0.0, noise_std=0.0))

        est = MinimapMotionEstimator()
        res = est.estimate(p1.crop_gray, p2.crop_gray, p1.terrain_mask, p2.terrain_mask)
        self.assertTrue(res.ok, f'仿射估计失败: {res}')
        self.assertAlmostEqual(5.0, res.player_dx_px, delta=0.8)
        self.assertAlmostEqual(-3.0, res.player_dy_px, delta=0.8)
        self.assertGreaterEqual(res.inlier_ratio, 0.6)

        ok_cons, err_cons = est.check_displacement_consistency(5.1, -2.9, res)
        self.assertTrue(ok_cons)
        self.assertLess(err_cons, 1.0)

        bad_cons, err_bad = est.check_displacement_consistency(25.0, -20.0, res)
        self.assertFalse(bad_cons)
        self.assertGreater(err_bad, 15.0)


class CoarseSearchTest(unittest.TestCase):
    def test_only_identical_coarse_inputs_reuse_search(self):
        rng = np.random.default_rng(104)
        locator = MinimapLocator(rng.integers(0, 255, (160, 160), np.uint8))
        locator._map_coarse = cv2.resize(locator.map_gray, (80, 80))
        image = locator._map_coarse[20:40, 30:50].copy()
        mask = np.full_like(image, 255)
        with patched.object(cv2, 'matchTemplate', wraps=cv2.matchTemplate) as match:
            first = locator._coarse_peak(image, mask)
            self.assertEqual(first[1], (30, 20))
            self.assertEqual(locator._coarse_peak(image.copy(), mask.copy()), first)
            self.assertEqual(match.call_count, 1)
            image[0, 0] ^= 1
            locator._coarse_peak(image, mask)
            mask[-1, -1] = 0
            locator._coarse_peak(image, mask)
            locator._map_coarse = locator._map_coarse.copy()
            locator._coarse_peak(image, mask)
            locator.reset()
            locator._coarse_peak(image, mask)
            self.assertEqual(match.call_count, 5)

    def test_repeated_coarse_peak_still_requires_new_full_resolution_match(self):
        from types import SimpleNamespace
        image = np.random.default_rng(204).integers(0, 255, (180, 180), np.uint8)
        locator = MinimapLocator(image)
        tile = image[50:90, 40:80].copy()
        sample = SimpleNamespace(crop_gray=tile, terrain_mask=np.full_like(tile, 255))
        with (patched.object(locator, '_ensure_map_features'),
              patched.object(locator, '_local_template_match',
                             side_effect=[(60, 70, .95), (None, None, 0)]) as refine,
              patched.object(cv2, 'matchTemplate', wraps=cv2.matchTemplate) as match):
            self.assertEqual(locator._global_resync(sample)[:2], (60, 70))
            self.assertIsNone(locator._global_resync(sample)[0])
            self.assertEqual(match.call_count, 1)
            self.assertEqual(refine.call_count, 2)


class MinimapLocatorTrajectoryBenchmarkTest(unittest.TestCase):
    """50 帧合成连续轨迹基准 + 遮挡/跳变门控 + 实机截图冒烟测试。"""

    @classmethod
    def setUpClass(cls):
        cls.map_path = ROOT / 'routes' / '_map-frame.png'
        cls.map_bgr = cv2.imread(str(cls.map_path))
        if cls.map_bgr is None:
            raise unittest.SkipTest('缺少 routes/_map-frame.png')

    def test_50_frame_continuous_trajectory_accuracy_and_speed(self):
        traj = _build_50_frame_trajectory()
        pre = MinimapPreprocessor()
        hd = HeadingEstimator()
        transform = MapCoordinateTransform(region_id='star_sea', origin_px=(537.0, 373.0))
        locator = MinimapLocator(self.map_bgr, transform=transform)

        errors = []
        tracking_times = []
        modes = []
        for idx, (gx, gy, hdeg) in enumerate(traj):
            ts = 100.0 + idx * 0.1
            frame = _render_minimap_on_frame(self.map_bgr, gx, gy, hdeg, noise_std=2.0, seed=idx + 1)
            patch = pre.preprocess(frame)
            h_est = hd.estimate(patch, timestamp_monotonic=ts)
            pose = locator.locate(patch, heading=h_est, timestamp_monotonic=ts)

            self.assertIsNotNone(pose.coord, f'第 {idx} 帧定位丢失: {pose}')
            ex, ey = transform.world_to_pixel(pose.coord)
            err = math.hypot(ex - gx, ey - gy)
            errors.append(err)
            modes.append(pose.tracking_mode)
            if pose.tracking_mode == 'tracking':
                tracking_times.append(pose.locate_ms)

        self.assertEqual('resync', modes[0], '冷启动首帧应通过全局 Re-sync 锁定')
        self.assertEqual(49, sum(1 for m in modes[1:] if m == 'tracking'), f'后续帧应全程 Tracking: {modes}')
        mean_err = sum(errors) / len(errors)
        max_err = max(errors)
        avg_track_ms = sum(tracking_times) / max(1, len(tracking_times))

        self.assertLess(mean_err, 3.0, f'50 帧平均误差超标: mean={mean_err:.3f}px')
        self.assertLess(max_err, 8.0, f'50 帧最大误差超标: max={max_err:.3f}px')
        self.assertLess(avg_track_ms, 15.0, f'Tracking 单帧耗时超标: {avg_track_ms:.3f}ms')

    def test_occlusion_and_spoofed_far_jump_are_gated_and_recovered(self):
        traj = _build_50_frame_trajectory()[:20]
        pre = MinimapPreprocessor()
        transform = MapCoordinateTransform(region_id='star_sea', origin_px=(537.0, 373.0))
        locator = MinimapLocator(self.map_bgr, transform=transform)

        # 前 8 帧正常建立跟踪
        last_good_px = None
        for idx in range(8):
            gx, gy, hdeg = traj[idx]
            patch = pre.preprocess(_render_minimap_on_frame(self.map_bgr, gx, gy, hdeg, seed=idx + 10))
            pose = locator.locate(patch, timestamp_monotonic=200.0 + idx * 0.1)
            self.assertIsNotNone(pose.coord)
            last_good_px = transform.world_to_pixel(pose.coord)

        # 插入 3 帧全白遮挡帧：必须全部判为 LOST/occluded，不污染滤波位置
        white_frame = np.full((NORM_HEIGHT, NORM_WIDTH, 3), 255, dtype=np.uint8)
        for k in range(3):
            p_occ = pre.preprocess(white_frame)
            pose_occ = locator.locate(p_occ, timestamp_monotonic=200.8 + k * 0.1)
            self.assertEqual(ConfidenceLevel.LOST, pose_occ.confidence_level)
            self.assertEqual('occluded', pose_occ.tracking_mode)
            self.assertIsNone(pose_occ.coord)

        # 恢复正常帧：因连续失锁达到 3 帧，自动 Re-sync 并无飞点恢复跟踪
        gx, gy, hdeg = traj[8]
        p_rec = pre.preprocess(_render_minimap_on_frame(self.map_bgr, gx, gy, hdeg, seed=99))
        pose_rec = locator.locate(p_rec, timestamp_monotonic=201.2)
        self.assertIsNotNone(pose_rec.coord)
        rx, ry = transform.world_to_pixel(pose_rec.coord)
        self.assertLess(math.hypot(rx - gx, ry - gy), 4.0)

        # 注入 1 帧伪造远距离跳变（底图完全不同区域 720, 360）：Tracking 不得飞到 (720, 360)
        p_jump = pre.preprocess(_render_minimap_on_frame(self.map_bgr, 720.0, 360.0, 0.0, seed=101))
        pose_jump = locator.locate(p_jump, timestamp_monotonic=201.3)
        if pose_jump.coord is not None:
            jx, jy = transform.world_to_pixel(pose_jump.coord)
            self.assertLess(math.hypot(jx - gx, jy - gy), 15.0, '远距离伪造跳变未被门控拦截')
        self.assertIn(pose_jump.confidence_level, (ConfidenceLevel.LOW, ConfidenceLevel.LOST))

        # 下一帧回到正常轨迹 (traj[9])：继续稳定跟踪
        gx9, gy9, h9 = traj[9]
        p_ok = pre.preprocess(_render_minimap_on_frame(self.map_bgr, gx9, gy9, h9, seed=102))
        pose_ok = locator.locate(p_ok, timestamp_monotonic=201.4)
        self.assertIsNotNone(pose_ok.coord)
        ox, oy = transform.world_to_pixel(pose_ok.coord)
        self.assertLess(math.hypot(ox - gx9, oy - gy9), 6.0)

    def test_real_world_png_pipeline_smoke_and_tracking_speed(self):
        world_path = ROOT / 'tests' / 'images' / 'world.png'
        if not world_path.is_file():
            self.skipTest('缺少 tests/images/world.png')
        img = cv2.imread(str(world_path))
        norm = cv2.resize(img, (NORM_WIDTH, NORM_HEIGHT), interpolation=cv2.INTER_AREA)

        pre = MinimapPreprocessor()
        hd = HeadingEstimator()
        locator = MinimapLocator(self.map_bgr)
        # 预置先验测试实机小地图在 Tracking 路径下的端到端性能与零崩溃
        locator.set_prior_pixel(450.0, 240.0, timestamp_monotonic=1.0)
        patch = pre.preprocess(norm)
        h_est = hd.estimate(patch, timestamp_monotonic=1.05)

        t0 = time.perf_counter()
        n = 15
        last_pose = None
        for i in range(n):
            last_pose = locator.locate(patch, heading=h_est, timestamp_monotonic=1.1 + i * 0.05)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / n
        self.assertIsNotNone(last_pose)
        self.assertEqual(h_est.heading_deg, last_pose.heading_deg)
        self.assertLess(avg_ms, 15.0, f'实机截图定位耗时超标: {avg_ms:.3f}ms')


if __name__ == '__main__':
    unittest.main(verbosity=2)
