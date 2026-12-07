"""P6-01 单元测试：历史固定路线清理、独立底图资产与纯 3D 大世界视频视觉学习引擎。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import subprocess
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

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _build_textured_base_map(size: int = 320) -> np.ndarray:
    """生成带高对比可匹配地标纹理的合成底图（供 VisionPipeline 小地图真实定位）。"""
    rng = np.random.default_rng(202612)
    base = np.full((size, size, 3), (75, 115, 85), dtype=np.uint8)
    for _ in range(120):
        cx = int(rng.integers(12, size - 12))
        cy = int(rng.integers(12, size - 12))
        r = int(rng.integers(4, 16))
        color = (
            int(rng.integers(35, 220)),
            int(rng.integers(45, 225)),
            int(rng.integers(35, 220)),
        )
        cv2.circle(base, (cx, cy), r, color, -1)
    for _ in range(45):
        p1 = (int(rng.integers(5, size - 5)), int(rng.integers(5, size - 5)))
        p2 = (int(rng.integers(5, size - 5)), int(rng.integers(5, size - 5)))
        cv2.line(base, p1, p2, (210, 195, 160), 2)
    return base


def _render_synthetic_gameplay_frame(
    base_map: np.ndarray,
    wx: float,
    wy: float,
    mm_cfg: MinimapConfig,
    *,
    material: str | None = None,
    with_prompt: bool = False,
) -> np.ndarray:
    """合成 960×540 模拟大世界帧：左上角真实小地图裁剪 + 中央 3D 视口采集物与 F 提示。"""
    frame = np.full((540, 960, 3), (95, 125, 100), dtype=np.uint8)

    # 1. 在左上角绘制随角色世界坐标 (wx, wy) 平移的圆形小地图
    cx_mm = int(round(mm_cfg.center_norm[0]))
    cy_mm = int(round(mm_cfg.center_norm[1]))
    r_mm = int(mm_cfg.radius_px)
    patch_size = r_mm * 2
    x0 = int(round(wx)) - r_mm
    y0 = int(round(wy)) - r_mm
    patch = base_map[y0:y0 + patch_size, x0:x0 + patch_size].copy()
    mask = np.zeros((patch_size, patch_size), dtype=np.uint8)
    cv2.circle(mask, (r_mm, r_mm), r_mm - 1, 255, -1)
    # 中心绘制朝向正东 (+x) 的白色角色箭头
    pts = np.array([[r_mm + 8, r_mm], [r_mm - 5, r_mm - 5], [r_mm - 2, r_mm], [r_mm - 5, r_mm + 5]], dtype=np.int32)
    cv2.fillPoly(patch, [pts], (250, 250, 250))

    dst = frame[cy_mm - r_mm:cy_mm + r_mm, cx_mm - r_mm:cx_mm + r_mm]
    dst[mask > 0] = patch[mask > 0]

    # 2. 在 3D 主画面视口绘制采集物外观与可选 F 拾取提示胶囊（严禁任何大地图标记）
    if material == 'stardust':
        cv2.circle(frame, (480, 310), 14, (240, 75, 245), -1)
    elif material == 'starlight_crystal':
        cv2.circle(frame, (480, 310), 14, (245, 220, 60), -1)
    if with_prompt:
        cv2.rectangle(frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(frame, (622, 287), (678, 298), (242, 242, 242), -1)
    return frame


class P601PurityAndMigrationTest(unittest.TestCase):
    """AST 零依赖门禁 + 历史路线彻底删除与 maps/wishfield/ 迁移核验。"""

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

    def test_legacy_routes_deleted_and_maps_wishfield_ready(self) -> None:
        for i in range(1, 9):
            p = REPO_ROOT / 'routes' / f'P{i}.json'
            self.assertFalse(p.exists(), f'历史固定路线文件未删除: {p}')

        wishfield_dir = REPO_ROOT / 'maps' / 'wishfield'
        for fname in ('_map-frame.png', '_manifest.json', '_stations.json'):
            self.assertTrue((wishfield_dir / fname).is_file(), f'缺少独立底图资产: {fname}')
        self.assertTrue((REPO_ROOT / 'configs' / 'collectible_profiles.json').is_file())


class OpenWorldVideoLearnerTest(unittest.TestCase):
    """合成跑图 .mp4 视频大世界学习闭环测试（小地图定位 + 3D 主画面拾取锚定 + ROAD 走廊）。"""

    def test_synthetic_mp4_video_learning_and_cli(self) -> None:
        base_map = _build_textured_base_map(320)
        mm_cfg = MinimapConfig()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            video_path = tmp / 'sim_run.mp4'
            db_path = tmp / 'learned.db'
            export_json = tmp / 'learned_world.json'
            terrain_json = tmp / 'learned_terrain.json'

            # 写入 22 帧 10 FPS 合成跑图视频：角色从 (100, 160) 沿正东走至 (163, 160)
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            writer = cv2.VideoWriter(str(video_path), fourcc, 10.0, (960, 540))
            self.assertTrue(writer.isOpened(), '无法创建临时测试 mp4 视频')
            try:
                for i in range(22):
                    wx = 100.0 + i * 3.0
                    wy = 165.0
                    mat = None
                    prompt = False
                    if i in (6, 7, 8):
                        # 3D 主画面出现紫粉星尘 + F 键交互提示
                        mat = 'stardust'
                        prompt = True
                    elif i in (14, 15, 16):
                        # 3D 主画面连续 3 帧出现青蓝星光结晶（视野发现补充）
                        mat = 'starlight_crystal'
                        prompt = False
                    frame = _render_synthetic_gameplay_frame(
                        base_map, wx, wy, mm_cfg, material=mat, with_prompt=prompt
                    )
                    writer.write(frame)
            finally:
                writer.release()

            region = RegionDescriptor(
                region_id='wishfield',
                name='Wishfield Sim',
                base_map_path='',
                image_size=(320, 320),
                bounds=WorldBounds(0.0, 0.0, 320.0, 320.0),
                transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
            )
            terrain = TerrainMap.create_passable_default(
                region, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS
            )
            detector = CollectibleDetector.from_profiles_json(
                REPO_ROOT / 'configs' / 'collectible_profiles.json'
            )
            vision = VisionPipeline(
                region_map=base_map,
                transform=MapCoordinateTransform(region_id='wishfield', origin_px=(0.0, 0.0)),
            )

            with NavDatabase(db_path) as db:
                rm = ResourceManager(db)
                learner = OpenWorldVideoLearner(
                    resource_manager=rm,
                    terrain_map=terrain,
                    detector=detector,
                    vision_pipeline=vision,
                    config=VideoLearningConfig(
                        region_id='wishfield',
                        sample_fps=10.0,
                        target_materials=('stardust', 'starlight_crystal'),
                        merge_radius=6.0,
                    ),
                )
                report = learner.learn_from_video(
                    video_path,
                    export_json_path=export_json,
                    terrain_json_path=terrain_json,
                )

                self.assertEqual(report.total_video_frames, 22)
                self.assertGreaterEqual(report.localized_frames, 16)
                self.assertGreaterEqual(report.localization_ratio, 0.70)
                self.assertGreaterEqual(report.pickup_events_confirmed, 1)
                self.assertGreaterEqual(report.learned_resource_nodes, 1)
                self.assertGreaterEqual(report.learned_road_cells, 4)

                # 验证数据库与导出 JSON 中已持久化学习到的资源节点
                db_nodes = rm.query_nodes(region_id='wishfield')
                self.assertGreaterEqual(len(db_nodes), 1)
                self.assertTrue(export_json.is_file())
                self.assertTrue(terrain_json.is_file())
                exported = json.loads(export_json.read_text(encoding='utf-8'))
                self.assertEqual(len(exported['resources']), len(db_nodes))

                # 验证走过的轨迹栅格已由 FLAT_GRASS 升级为 ROAD
                from core.contracts import WorldCoord
                mid_cell = terrain.world_to_grid(WorldCoord('wishfield', 125.0, 165.0))
                self.assertEqual(terrain.get_cell_terrain(mid_cell[0], mid_cell[1]), TerrainType.ROAD)

            # 同步验证 start_nav.py --learn-video --learn-only CLI 入口可正常退出
            map_dir_tmp = tmp / 'map_sim'
            map_dir_tmp.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(map_dir_tmp / '_map-frame.png'), base_map)
            (map_dir_tmp / '_manifest.json').write_text(
                json.dumps({'width': 320, 'height': 320, 'origin': [0.0, 0.0], 'file': '_map-frame.png'}),
                encoding='utf-8',
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / 'start_nav.py'),
                    '--learn-video',
                    str(video_path),
                    '--learn-only',
                    '--map-dir',
                    str(map_dir_tmp),
                    '--db',
                    str(tmp / 'cli_learned.db'),
                    '--learned-json',
                    str(tmp / 'cli_learned.json'),
                    '--sample-fps',
                    '10.0',
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f'CLI 学习失败: stderr={proc.stderr}')
            cli_report = json.loads(proc.stdout)
            self.assertGreaterEqual(cli_report['learned_resource_nodes'], 1)
            self.assertGreaterEqual(cli_report['learned_road_cells'], 4)


if __name__ == '__main__':
    unittest.main()
