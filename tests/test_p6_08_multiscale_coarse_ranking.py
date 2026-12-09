"""P6-08 单元测试：异构分辨率底图多尺度粗筛 Top-2、低倍率精搜门禁与连续尺度锁定跟踪。"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.mapping import CoordinateTransform, RegionDescriptor, TerrainMap, TerrainType, WorldBounds  # noqa: E402
from core.resource import ResourceManager  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.vision import (  # noqa: E402
    CollectibleDetector,
    LocatorConfig,
    MapCoordinateTransform,
    MinimapConfig,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VisionPipeline,
)

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_textured_map(w: int, h: int, seed: int) -> np.ndarray:
    """生成高纹理辨识度的模拟区域地形底图。"""
    rng = np.random.default_rng(seed)
    base = np.full((h, w, 3), (120, 145, 115), dtype=np.uint8)
    for _ in range(260):
        cx = int(rng.integers(20, w - 20))
        cy = int(rng.integers(20, h - 20))
        rx = int(rng.integers(8, 36))
        ry = int(rng.integers(8, 36))
        col = (int(rng.integers(40, 220)), int(rng.integers(40, 220)), int(rng.integers(40, 220)))
        cv2.ellipse(base, (cx, cy), (rx, ry), float(rng.integers(0, 180)), 0, 360, col, -1)
    for _ in range(90):
        p1 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        p2 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        cv2.line(base, p1, p2, (215, 220, 200), 2)
    return base


def _embed_zoomed_minimap(
    region_map_bgr: np.ndarray,
    map_cx: int,
    map_cy: int,
    scale_factor: float = 0.20,
    mm_cx: int = 90,
    mm_cy: int = 82,
    mm_r: int = 51,
) -> np.ndarray:
    """从区域底图按 scale_factor（底图像素 / 小地图像素，例如 0.20）截取局部并放大嵌入 960x540 左上角小地图。"""
    frame = np.full((540, 960, 3), (85, 110, 95), dtype=np.uint8)
    half_map = max(8, int(round(mm_r * scale_factor)))
    crop = region_map_bgr[map_cy - half_map:map_cy + half_map, map_cx - half_map:map_cx + half_map]
    zoomed = cv2.resize(crop, (mm_r * 2, mm_r * 2), interpolation=cv2.INTER_LINEAR)
    yy, xx = np.ogrid[:mm_r * 2, :mm_r * 2]
    circle_mask = (xx - mm_r) ** 2 + (yy - mm_r) ** 2 <= (mm_r - 2) ** 2
    roi = frame[mm_cy - mm_r:mm_cy + mm_r, mm_cx - mm_r:mm_cx + mm_r]
    roi[circle_mask] = zoomed[circle_mask]
    cv2.circle(frame, (mm_cx, mm_cy), mm_r, (235, 235, 235), 2)
    return frame


class P608PurityAstTest(unittest.TestCase):
    """AST 零禁用依赖门禁。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py')))
        targets.extend([
            REPO_ROOT / 'start_nav.py',
            REPO_ROOT / 'tools' / 'learn_from_video.py',
        ])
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


class MultiscaleHeterogeneousCoarseRankingTest(unittest.TestCase):
    """异构尺寸底图（1024px 全景低倍率 + 1920px 常规高分辨率）粗筛 Top-2 与低倍率锁定跟踪测试。"""

    def test_coarse_ranking_selects_panoramic_low_scale_region_and_tracks(self) -> None:
        map_target = _make_textured_map(1024, 1024, seed=101)
        map_distractor_1024 = _make_textured_map(1024, 1024, seed=202)
        map_highres_1920 = _make_textured_map(1920, 1080, seed=303)

        mm_cfg = MinimapConfig(center_norm=(90.0, 82.0), radius_px=51, auto_detect_circle=False)
        loc_cfg = LocatorConfig(
            multiscale_enabled=True,
            multiscale_factors=(0.16, 0.20, 0.28, 0.50, 1.0),
            min_multiscale_tpl_px=14,
            resync_min_verify_score=0.55,
        )

        pipelines = {}
        terrains = {}
        for rid, mimg in (
            ('star_sea', map_highres_1920),
            ('stoneville', map_distractor_1024),
            ('wishing_woods', map_target),
        ):
            h, w = mimg.shape[:2]
            reg = RegionDescriptor(
                region_id=rid,
                name=rid,
                base_map_path='',
                image_size=(w, h),
                bounds=WorldBounds(0.0, 0.0, float(w), float(h)),
                transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
            )
            terrains[rid] = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
            pipelines[rid] = VisionPipeline(
                region_map=mimg,
                transform=MapCoordinateTransform(region_id=rid, origin_px=(0.0, 0.0)),
                minimap_config=mm_cfg,
                locator_config=loc_cfg,
            )

        frame1 = _embed_zoomed_minimap(map_target, map_cx=512, map_cy=512, scale_factor=0.20)
        frame2 = _embed_zoomed_minimap(map_target, map_cx=514, map_cy=512, scale_factor=0.20)

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            learner = OpenWorldVideoLearner(
                resource_manager=rm,
                terrain_map=terrains['star_sea'],
                detector=CollectibleDetector(),
                region_pipelines=pipelines,
                region_terrains=terrains,
                config=VideoLearningConfig(
                    region_id='star_sea',
                    coarse_resync_enabled=True,
                    coarse_scale_factors=(0.16, 0.20, 0.28, 0.50, 0.80),
                    coarse_top_k=2,
                    coarse_min_tpl_px=14,
                    lost_resync_interval=1,
                ),
            )

            # 1. 粗筛 Top-2 必须包含真实目标低倍率全景区域 wishing_woods
            top2 = learner._rank_regions_coarse(frame1)
            self.assertEqual(len(top2), 2)
            self.assertIn('wishing_woods', top2, f'目标低倍率全景区域未进入粗筛 Top-2: {top2}')

            # 2. 全链路连续两帧学习：冷启动锁定 wishing_woods（locked_scale ≈ 0.20），第二帧保持连续跟踪
            rep = learner.learn_from_frames([(0.0, frame1), (0.5, frame2)])
            self.assertIn('wishing_woods', rep.regions_detected)
            self.assertGreaterEqual(rep.localized_frames, 2)
            self.assertAlmostEqual(pipelines['wishing_woods'].locator.locked_scale, 0.20, delta=0.05)


if __name__ == '__main__':
    unittest.main()
