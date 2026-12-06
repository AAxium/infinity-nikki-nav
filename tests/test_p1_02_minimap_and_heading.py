"""P1-02 单元测试：core/vision 小地图圆形去边预处理、角色朝向角基准测试与实机截图冒烟验证。

覆盖：
  1. AST 纯度检查：core/vision/ 对 ok / pynput / PySide6 / shiboken6 导入数为 0。
  2. 掩膜与遮挡检测：四角、外环 UI 边框、中心玩家区严格置 0；全黑帧/过曝/平坦遮挡触发高遮挡比例告警。
  3. 24 角度合成基准（0°~345°，步长 15°）：平均误差 < 3.0°、最大误差 < 6.0°（零 180° 反转），
     并验证跨 -180°/+180°（0°/360°）边界的连续角速度无跳变。
  4. 实机截图离线冒烟测试（tests/images/world.png 与 map.png）：验证尺寸、有效地形掩膜比例、
     朝向解算与单帧预处理+朝向耗时 < 5 ms。
"""
from __future__ import annotations

import ast
import math
from pathlib import Path
import sys
import time
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.contracts import FramePacket, NORM_HEIGHT, NORM_WIDTH  # noqa: E402
from core.vision import (  # noqa: E402
    HeadingConfig,
    HeadingEstimator,
    MinimapConfig,
    MinimapPreprocessor,
    angular_diff_deg,
    vector_to_heading_deg,
    wrap_angle_deg,
)


def _make_synthetic_world_frame(
    heading_deg: float,
    center: tuple[float, float] = (90.0, 60.0),
    radius: int = 53,
    with_cone: bool = True,
    with_yellow_dot: bool = False,
) -> np.ndarray:
    """生成 960x540 含逼真纹理背景、圆形小地图边框、视野光锥与青白色玩家箭头的合成帧。"""
    rng = np.random.default_rng(42)
    frame = rng.integers(55, 115, size=(NORM_HEIGHT, NORM_WIDTH, 3), dtype=np.uint8)
    cx, cy = int(round(center[0])), int(round(center[1]))

    # 在小地图内部绘制低饱和自然地形纹理（草地/道路灰度层次）
    yy, xx = np.ogrid[:NORM_HEIGHT, :NORM_WIDTH]
    dist = np.hypot(xx - cx, yy - cy)
    in_map = dist <= radius
    frame[in_map, 0] = rng.integers(60, 105, size=int(np.count_nonzero(in_map)), dtype=np.uint8)
    frame[in_map, 1] = rng.integers(90, 140, size=int(np.count_nonzero(in_map)), dtype=np.uint8)
    frame[in_map, 2] = rng.integers(65, 110, size=int(np.count_nonzero(in_map)), dtype=np.uint8)

    # 绘制外圈装饰 UI 边框（r > 0.90 R）
    cv2.circle(frame, (cx, cy), radius, (215, 200, 175), thickness=4)

    # 角度约定：正东=0°，正北=+90°（图像坐标系 dy = -sin(theta)）
    rad = math.radians(heading_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    px, py = -uy, ux  # 左法向量

    # 可选：绘制半透明亮色视野扇形光锥
    if with_cone:
        cone_overlay = frame.copy()
        cone_pts = [(cx, cy)]
        for a_off in np.linspace(-28.0, 28.0, 15):
            ar = math.radians(heading_deg + float(a_off))
            cone_pts.append((
                int(round(cx + math.cos(ar) * (radius * 0.62))),
                int(round(cy - math.sin(ar) * (radius * 0.62))),
            ))
        cv2.fillPoly(cone_overlay, [np.array(cone_pts, dtype=np.int32)], (235, 238, 240))
        frame = cv2.addWeighted(cone_overlay, 0.55, frame, 0.45, 0.0)

    # 可选：绘制高饱和度任务黄点（测试 UI 图标抑制）
    if with_yellow_dot:
        cv2.circle(frame, (cx + 22, cy + 16), 4, (0, 235, 255), thickness=-1)

    # 绘制青白色燕尾形玩家箭头（BGR=(245, 235, 130) -> HSV 约 H=92, S=119, V=245）
    # 尖端延伸 10px，左右尾翼各回缩 6px、张开 5.5px，尾部凹陷回缩 2px
    tip = (cx + ux * 10.5, cy + uy * 10.5)
    left_wing = (cx - ux * 6.0 + px * 5.5, cy - uy * 6.0 + py * 5.5)
    notch = (cx - ux * 2.0, cy - uy * 2.0)
    right_wing = (cx - ux * 6.0 - px * 5.5, cy - uy * 6.0 - py * 5.5)
    arrow_poly = np.array([tip, left_wing, notch, right_wing], dtype=np.float64)
    cv2.fillPoly(frame, [np.round(arrow_poly).astype(np.int32)], (245, 235, 130))
    return frame


class VisionPurityAstTest(unittest.TestCase):
    """AST 纯度测试：core/vision/ 严禁依赖 ok / pynput / PySide6 / shiboken6。"""

    FORBIDDEN = {'ok', 'pynput', 'PySide6', 'shiboken6'}

    def test_core_vision_zero_forbidden_imports(self):
        vision_dir = ROOT / 'core' / 'vision'
        py_files = sorted(vision_dir.rglob('*.py'))
        self.assertGreaterEqual(len(py_files), 3)
        violations = []
        for path in py_files:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in self.FORBIDDEN:
                            violations.append((path.name, node.lineno, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in self.FORBIDDEN:
                        violations.append((path.name, node.lineno, node.module))
        self.assertEqual([], violations, f'发现禁止依赖: {violations}')


class MinimapPreprocessorTest(unittest.TestCase):
    """小地图裁剪、双环去边掩膜、UI 图标抑制与遮挡告警测试。"""

    def test_annular_mask_excludes_corners_outer_rim_center_and_ui_markers(self):
        frame = _make_synthetic_world_frame(heading_deg=45.0, with_yellow_dot=True)
        pre = MinimapPreprocessor()
        patch = pre.preprocess(frame)
        r = patch.radius_px
        self.assertEqual((2 * r, 2 * r, 3), patch.crop_bgr.shape)
        self.assertEqual((2 * r, 2 * r), patch.crop_gray.shape)
        self.assertEqual((2 * r, 2 * r), patch.terrain_mask.shape)
        self.assertFalse(patch.is_occluded)
        self.assertLess(patch.ui_occluded_ratio, 0.25)

        # 四角必须严格为 0
        for corner in ((0, 0), (0, 2 * r - 1), (2 * r - 1, 0), (2 * r - 1, 2 * r - 1)):
            self.assertEqual(0, int(patch.terrain_mask[corner[1], corner[0]]))
        # 外环 UI 边框（r > 0.88 R）必须严格为 0
        self.assertEqual(0, int(patch.terrain_mask[r, 2]))
        self.assertEqual(0, int(patch.terrain_mask[2, r]))
        # 中心玩家区域（r < 0.16 R）必须严格为 0
        self.assertEqual(0, int(patch.terrain_mask[r, r]))
        # 黄色任务点（相对中心 +22, +16）应被 UI 抑制置 0
        self.assertEqual(0, int(patch.terrain_mask[r + 16, r + 22]))
        # 环形有效地形区域保留足够像素
        valid_ratio = float(np.count_nonzero(patch.terrain_mask)) / float(patch.terrain_mask.size)
        self.assertGreater(valid_ratio, 0.40)

    def test_black_and_overexposed_frames_trigger_occlusion_alert(self):
        pre = MinimapPreprocessor()
        black = np.zeros((NORM_HEIGHT, NORM_WIDTH, 3), dtype=np.uint8)
        p_black = pre.preprocess(black)
        self.assertTrue(p_black.is_occluded)
        self.assertGreaterEqual(p_black.ui_occluded_ratio, 0.95)
        self.assertEqual(0, int(np.count_nonzero(p_black.terrain_mask)))

        white = np.full((NORM_HEIGHT, NORM_WIDTH, 3), 255, dtype=np.uint8)
        p_white = pre.preprocess(white)
        self.assertTrue(p_white.is_occluded)
        self.assertGreaterEqual(p_white.ui_occluded_ratio, 0.95)

    def test_custom_config_and_frame_packet_input(self):
        cfg = MinimapConfig(center_norm=(120.0, 80.0), radius_px=40)
        frame = _make_synthetic_world_frame(heading_deg=90.0, center=(120.0, 80.0), radius=40)
        pkt = FramePacket(
            frame_id=1,
            timestamp_monotonic=10.0,
            raw_bgr=frame,
            norm_bgr=frame,
            raw_size=(NORM_WIDTH, NORM_HEIGHT),
            client_rect=(0, 0, NORM_WIDTH, NORM_HEIGHT),
            is_foreground=True,
        )
        patch = MinimapPreprocessor(cfg).preprocess(pkt)
        self.assertEqual((80, 80, 3), patch.crop_bgr.shape)
        self.assertEqual((120.0, 80.0), patch.center_norm)


class HeadingEstimatorBenchmarkTest(unittest.TestCase):
    """24 角度合成精度基准与跨边界连续角速度测试。"""

    def test_synthetic_24_angles_accuracy_and_zero_180_flip(self):
        pre = MinimapPreprocessor()
        est = HeadingEstimator()
        errors = []
        for deg in range(0, 360, 15):
            expected = wrap_angle_deg(deg)
            frame = _make_synthetic_world_frame(heading_deg=expected, with_cone=True)
            patch = pre.preprocess(frame)
            res = est.estimate(patch, timestamp_monotonic=1.0 + deg * 0.01)
            self.assertIsNotNone(res.heading_deg, f'角度 {deg}° 解算失败: {res}')
            self.assertGreater(res.heading_confidence, 0.5)
            err = abs(angular_diff_deg(res.heading_deg, expected))
            errors.append(err)

        mean_err = sum(errors) / len(errors)
        max_err = max(errors)
        self.assertLess(mean_err, 3.0, f'平均误差超标: mean={mean_err:.3f}°, errors={errors}')
        self.assertLess(max_err, 6.0, f'最大误差超标: max={max_err:.3f}°, errors={errors}')

    def test_angular_velocity_continuity_across_wrap_boundary(self):
        # 先验证角度差函数在 -180°/+180° 与 0°/360° 边界无跳变
        self.assertAlmostEqual(20.0, angular_diff_deg(-170.0, 170.0), places=5)
        self.assertAlmostEqual(-20.0, angular_diff_deg(170.0, -170.0), places=5)
        self.assertAlmostEqual(10.0, angular_diff_deg(5.0, 355.0), places=5)

        pre = MinimapPreprocessor()
        est = HeadingEstimator()
        # 从 +165° 逆时针跨边界转到 -165°（实际转过 +30°），耗时 0.5s -> 理论角速度 +60.0 deg/s
        p1 = pre.preprocess(_make_synthetic_world_frame(heading_deg=165.0))
        r1 = est.estimate(p1, timestamp_monotonic=100.0)
        self.assertIsNone(r1.angular_velocity_dps)

        p2 = pre.preprocess(_make_synthetic_world_frame(heading_deg=-165.0))
        r2 = est.estimate(p2, timestamp_monotonic=100.5)
        self.assertIsNotNone(r2.angular_velocity_dps)
        self.assertAlmostEqual(60.0, r2.angular_velocity_dps, delta=8.0)

        # 再顺时针跨边界转回 +165°（实际转过 -30°），耗时 0.5s -> 理论角速度 -60.0 deg/s
        p3 = pre.preprocess(_make_synthetic_world_frame(heading_deg=165.0))
        r3 = est.estimate(p3, timestamp_monotonic=101.0)
        self.assertAlmostEqual(-60.0, r3.angular_velocity_dps, delta=8.0)


class RealScreenshotSmokeTest(unittest.TestCase):
    """使用 tests/images/ 真实实机截图验证全流程与单帧耗时 (< 5 ms)。"""

    def test_world_png_minimap_and_heading_under_5ms(self):
        world_path = ROOT / 'tests' / 'images' / 'world.png'
        if not world_path.is_file():
            self.skipTest('缺少 tests/images/world.png')
        img = cv2.imread(str(world_path))
        self.assertIsNotNone(img)
        norm = cv2.resize(img, (NORM_WIDTH, NORM_HEIGHT), interpolation=cv2.INTER_AREA)

        pre = MinimapPreprocessor()
        est = HeadingEstimator()

        # 预热 1 次后计时 20 帧取均值
        patch = pre.preprocess(norm)
        res = est.estimate(patch, timestamp_monotonic=1.0)
        self.assertEqual((106, 106, 3), patch.crop_bgr.shape)
        self.assertFalse(patch.is_occluded)
        valid_ratio = float(np.count_nonzero(patch.terrain_mask)) / float(patch.terrain_mask.size)
        self.assertGreater(valid_ratio, 0.35)
        self.assertIsNotNone(res.heading_deg, f'world.png 未解算出朝向: {res}')
        self.assertGreater(res.heading_confidence, 0.45)

        # 与旧 tasks/dust_vision.minimap_heading ([0.9532, 0.3022] -> -17.59°) 交叉核验一致性
        ref_deg = vector_to_heading_deg(0.95324962, 0.30218399)
        diff_to_ref = abs(angular_diff_deg(res.heading_deg, ref_deg))
        self.assertLess(diff_to_ref, 15.0, f'与参考朝向偏差过大: est={res.heading_deg}, ref={ref_deg}')

        t0 = time.perf_counter()
        n_runs = 20
        for i in range(n_runs):
            p = pre.preprocess(norm)
            est.estimate(p, timestamp_monotonic=2.0 + i * 0.05)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / n_runs
        self.assertLess(avg_ms, 5.0, f'单帧预处理+朝向耗时超标: {avg_ms:.3f} ms')

    def test_big_map_screen_does_not_hallucinate_heading(self):
        map_path = ROOT / 'tests' / 'images' / 'map.png'
        if not map_path.is_file():
            self.skipTest('缺少 tests/images/map.png')
        img = cv2.imread(str(map_path))
        norm = cv2.resize(img, (NORM_WIDTH, NORM_HEIGHT), interpolation=cv2.INTER_AREA)
        patch = MinimapPreprocessor().preprocess(norm)
        res = HeadingEstimator().estimate(patch, timestamp_monotonic=1.0)
        self.assertIsNone(res.heading_deg)
        self.assertEqual(0.0, res.heading_confidence)


if __name__ == '__main__':
    unittest.main(verbosity=2)
