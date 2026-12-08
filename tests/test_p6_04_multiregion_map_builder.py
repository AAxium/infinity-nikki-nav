"""P6-04 单元测试：多区域地图归档、大地图截图自动裁边拼接与跨区域视频自动切换学习。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sys
import tempfile
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.mapping import (  # noqa: E402
    CoordinateTransform,
    RegionDescriptor,
    TerrainMap,
    TerrainType,
    WorldBounds,
)
from core.resource import ResourceManager  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.vision import (  # noqa: E402
    CollectibleDetector,
    MapCoordinateTransform,
    MinimapConfig,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VisionPipeline,
)
from tools.build_region_map import build_region_map  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_distinct_map(seed: int, base_bgr: tuple[int, int, int], w: int = 320, h: int = 320) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), base_bgr, dtype=np.uint8)
    for _ in range(160):
        cx = int(rng.integers(10, w - 10))
        cy = int(rng.integers(10, h - 10))
        r = int(rng.integers(4, 15))
        # 自然地形低中饱和度色块，避免误触发高饱和度 UI 图标遮挡过滤
        color = (
            int(rng.integers(55, 165)),
            int(rng.integers(65, 175)),
            int(rng.integers(55, 160)),
        )
        cv2.circle(img, (cx, cy), r, color, -1)
    for _ in range(60):
        p1 = (int(rng.integers(4, w - 4)), int(rng.integers(4, h - 4)))
        p2 = (int(rng.integers(4, w - 4)), int(rng.integers(4, h - 4)))
        cv2.line(img, p1, p2, (165, 160, 145), 2)
    return img


def _render_minimap_frame(
    base_map: np.ndarray,
    wx: float,
    wy: float,
    mm_cfg: MinimapConfig,
    *,
    with_orb: bool = False,
) -> np.ndarray:
    frame = np.full((540, 960, 3), (75, 85, 80), dtype=np.uint8)
    cx = int(round(mm_cfg.center_norm[0]))
    cy = int(round(mm_cfg.center_norm[1]))
    r = int(mm_cfg.radius_px)
    x0 = int(round(wx)) - r
    y0 = int(round(wy)) - r
    patch = base_map[y0:y0 + 2 * r, x0:x0 + 2 * r].copy()
    mask = np.zeros((2 * r, 2 * r), dtype=np.uint8)
    cv2.circle(mask, (r, r), r - 1, 255, -1)
    pts = np.array([[r + 7, r], [r - 4, r - 4], [r - 2, r], [r - 4, r + 4]], dtype=np.int32)
    cv2.fillPoly(patch, [pts], (250, 250, 250))
    dst = frame[cy - r:cy + r, cx - r:cx + r]
    dst[mask > 0] = patch[mask > 0]
    if with_orb:
        cv2.circle(frame, (480, 285), 13, (220, 242, 255), -1)
    return frame


class P604PurityAndArchiveTest(unittest.TestCase):
    """AST 零依赖门禁与 maps/star_sea/ 归档完整性校验。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py')))
        targets.extend([
            REPO_ROOT / 'start_nav.py',
            REPO_ROOT / 'tools' / 'learn_from_video.py',
            REPO_ROOT / 'tools' / 'build_region_map.py',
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

    def test_star_sea_archive_ready_and_wishfield_compat_kept(self) -> None:
        for folder in ('star_sea', 'wishfield'):
            d = REPO_ROOT / 'maps' / folder
            for fname in ('_map-frame.png', '_manifest.json', '_stations.json'):
                self.assertTrue((d / fname).is_file(), f'缺少 {folder}/{fname}')


class RegionMapStitchBuilderTest(unittest.TestCase):
    """大地图截图自动裁除侧边栏 UI 与多张重叠截图无缝拼接测试。"""

    def test_crop_ui_and_stitch_three_overlapping_tiles(self) -> None:
        world_canvas = _make_distinct_map(20261204, (65, 110, 78), w=720, h=420)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            raw_dir = tmp / 'raw_miraland'
            out_dir = tmp / 'out_miraland'
            raw_dir.mkdir(parents=True, exist_ok=True)

            # 从大图截取 3 张水平重叠块，并外包模拟游戏大地图左右/上下半透明 UI 栏
            tile_w, tile_h = 340, 280
            for idx, x_start in enumerate((20, 180, 340), start=1):
                tile = world_canvas[70:70 + tile_h, x_start:x_start + tile_w]
                # 外包 UI 边框（左 14%、右 10%、上 8%、下 6%）
                full_w = int(round(tile_w / (1.0 - 0.14 - 0.10)))
                full_h = int(round(tile_h / (1.0 - 0.08 - 0.06)))
                shot = np.full((full_h, full_w, 3), (25, 25, 30), dtype=np.uint8)
                ox = int(round(full_w * 0.14))
                oy = int(round(full_h * 0.08))
                shot[oy:oy + tile_h, ox:ox + tile_w] = tile
                cv2.imencode('.png', shot)[1].tofile(str(raw_dir / f'shot_{idx:02d}.png'))

            summary = build_region_map(
                region_id='miraland',
                input_dir=raw_dir,
                out_dir=out_dir,
            )
            self.assertEqual(summary['input_images'], 3)
            self.assertEqual(summary['stitched_count'], 3)
            # 3 张重叠拼接后宽度应显著大于单张 tile_w (340)，接近 660
            self.assertGreater(summary['output_width'], 520)
            self.assertTrue((out_dir / '_map-frame.png').is_file())
            self.assertTrue((out_dir / '_manifest.json').is_file())
            self.assertTrue((out_dir / '_stations.json').is_file())

            manifest = json.loads((out_dir / '_manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['region_id'], 'miraland')
            self.assertEqual(manifest['world_width'], summary['output_width'])
            self.assertEqual(manifest['world_height'], summary['output_height'])
            self.assertEqual(manifest['file'], '_map-frame.png')


class MultiRegionVideoSwitchingTest(unittest.TestCase):
    """跨区域视频学习自动切换测试（miraland -> firework_isles 自动切换归属并分别落库）。"""

    def test_auto_region_switch_and_separate_db_attribution(self) -> None:
        map_m = _make_distinct_map(1001, (60, 120, 75), w=320, h=320)
        map_f = _make_distinct_map(2002, (110, 65, 95), w=320, h=320)
        mm_cfg = MinimapConfig(center_norm=(90.0, 82.0), radius_px=51, auto_detect_circle=False)

        def _make_region_pair(rid: str, bmap: np.ndarray):
            reg = RegionDescriptor(
                region_id=rid,
                name=rid,
                base_map_path='',
                image_size=(320, 320),
                bounds=WorldBounds(0.0, 0.0, 320.0, 320.0),
                transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
            )
            tmap = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
            vp = VisionPipeline(
                region_map=bmap,
                transform=MapCoordinateTransform(region_id=rid, origin_px=(0.0, 0.0)),
                minimap_config=mm_cfg,
            )
            return tmap, vp

        tm_m, vp_m = _make_region_pair('miraland', map_m)
        tm_f, vp_f = _make_region_pair('firework_isles', map_f)

        frames = []
        # 前 8 帧在 miraland（第 2-3 帧出现星光光球，第 4 帧消失 -> 触碰吸收）
        for i in range(8):
            frames.append((i * 0.2, _render_minimap_frame(map_m, 110.0 + i * 3.0, 165.0, mm_cfg, with_orb=(i in (2, 3)))))
        # 后 10 帧跨海切至 firework_isles（第 13-14 帧出现星光光球，第 15 帧消失 -> 触碰吸收）
        for j in range(10):
            idx = 8 + j
            frames.append((idx * 0.2, _render_minimap_frame(map_f, 130.0 + j * 3.0, 155.0, mm_cfg, with_orb=(j in (5, 6)))))

        detector = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / 'multi_region.db'
            export_json = Path(tmpdir) / 'multi_region_learned.json'
            with NavDatabase(db_path) as db:
                rm = ResourceManager(db)
                learner = OpenWorldVideoLearner(
                    resource_manager=rm,
                    terrain_map=tm_m,
                    detector=detector,
                    region_pipelines={'miraland': vp_m, 'firework_isles': vp_f},
                    region_terrains={'miraland': tm_m, 'firework_isles': tm_f},
                    config=VideoLearningConfig(
                        region_id='miraland',
                        target_materials=('starlight_pursuit',),
                        merge_radius=6.0,
                        region_switch_lost_frames=1,
                    ),
                )
                rep = learner.learn_from_frames(frames, export_json_path=export_json)
                self.assertEqual(set(rep.regions_detected), {'miraland', 'firework_isles'})
                self.assertGreaterEqual(rep.contact_pickups_confirmed, 2)

                nodes_m = rm.query_nodes(region_id='miraland')
                nodes_f = rm.query_nodes(region_id='firework_isles')
                self.assertGreaterEqual(len(nodes_m), 1, 'miraland 应落库至少 1 个采集点')
                self.assertGreaterEqual(len(nodes_f), 1, 'firework_isles 应落库至少 1 个采集点')

                # 两个区域的地形图均应学到各自走过的 ROAD 走廊
                self.assertGreater(int(np.sum(tm_m.terrain_grid == int(TerrainType.ROAD))), 0)
                self.assertGreater(int(np.sum(tm_f.terrain_grid == int(TerrainType.ROAD))), 0)


if __name__ == '__main__':
    unittest.main()
