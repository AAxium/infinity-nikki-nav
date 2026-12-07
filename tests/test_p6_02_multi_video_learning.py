"""P6-02 单元测试：「星光的追寻」视觉配置、多集视频连续学习与跨视频空间去重。"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import WorldCoord  # noqa: E402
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
    MinimapMotionEstimator,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VisionPipeline,
    load_profiles_from_json,
)

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _build_textured_base_map(size: int = 320) -> np.ndarray:
    rng = np.random.default_rng(20261202)
    base = np.full((size, size, 3), (75, 115, 85), dtype=np.uint8)
    for _ in range(130):
        cx = int(rng.integers(12, size - 12))
        cy = int(rng.integers(12, size - 12))
        r = int(rng.integers(4, 16))
        color = (
            int(rng.integers(35, 220)),
            int(rng.integers(45, 225)),
            int(rng.integers(35, 220)),
        )
        cv2.circle(base, (cx, cy), r, color, -1)
    for _ in range(50):
        p1 = (int(rng.integers(5, size - 5)), int(rng.integers(5, size - 5)))
        p2 = (int(rng.integers(5, size - 5)), int(rng.integers(5, size - 5)))
        cv2.line(base, p1, p2, (210, 195, 160), 2)
    return base


def _render_frame(
    base_map: np.ndarray,
    wx: float,
    wy: float,
    mm_cfg: MinimapConfig,
    *,
    with_starlight_orb: bool = False,
    with_prompt: bool = False,
) -> np.ndarray:
    frame = np.full((540, 960, 3), (95, 125, 100), dtype=np.uint8)
    cx_mm = int(round(mm_cfg.center_norm[0]))
    cy_mm = int(round(mm_cfg.center_norm[1]))
    r_mm = int(mm_cfg.radius_px)
    patch_size = r_mm * 2
    x0 = int(round(wx)) - r_mm
    y0 = int(round(wy)) - r_mm
    patch = base_map[y0:y0 + patch_size, x0:x0 + patch_size].copy()
    mask = np.zeros((patch_size, patch_size), dtype=np.uint8)
    cv2.circle(mask, (r_mm, r_mm), r_mm - 1, 255, -1)
    pts = np.array([[r_mm + 8, r_mm], [r_mm - 5, r_mm - 5], [r_mm - 2, r_mm], [r_mm - 5, r_mm + 5]], dtype=np.int32)
    cv2.fillPoly(patch, [pts], (250, 250, 250))
    dst = frame[cy_mm - r_mm:cy_mm + r_mm, cx_mm - r_mm:cx_mm + r_mm]
    dst[mask > 0] = patch[mask > 0]

    if with_starlight_orb:
        # 3D 大世界「星光的追寻」青白/金白高亮度发光光团（高明度低中饱和度）
        cv2.circle(frame, (480, 310), 14, (245, 248, 225), -1)
    if with_prompt:
        cv2.rectangle(frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(frame, (622, 287), (678, 298), (242, 242, 242), -1)
    return frame


def _write_mp4(path: Path, frames: list[np.ndarray], fps: float = 10.0) -> None:
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    writer = cv2.VideoWriter(str(path), fourcc, fps, (960, 540))
    if not writer.isOpened():
        raise RuntimeError(f'无法创建临时视频: {path}')
    try:
        for f in frames:
            writer.write(f)
    finally:
        writer.release()


class P602PurityAndConfigTest(unittest.TestCase):
    """AST 零依赖门禁、.gitignore 视频忽略规则与 starlight_pursuit 视觉配置校验。"""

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

    def test_gitignore_and_starlight_pursuit_profile(self) -> None:
        gitignore_text = (REPO_ROOT / '.gitignore').read_text(encoding='utf-8')
        for rule in ('videos/', '*.mp4', '*.mkv', '*.flv', '*.mov'):
            self.assertIn(rule, gitignore_text, f'.gitignore 缺少规则: {rule}')

        profiles = load_profiles_from_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        self.assertIn('starlight_pursuit', profiles)

        det = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        base_map = _build_textured_base_map(320)
        orb_frame = _render_frame(base_map, 120.0, 165.0, MinimapConfig(), with_starlight_orb=True, with_prompt=True)
        res = det.detect(orb_frame, target_material='starlight_pursuit')
        self.assertTrue(res.detected)
        self.assertTrue(res.prompt_visible)
        self.assertEqual(res.material_type, 'starlight_pursuit')


class MultiVideoLearningTest(unittest.TestCase):
    """「星光的追寻」上下两集连续学习、跨视频去重、ROAD 走廊累积与 CLI --video-dir 测试。"""

    def test_two_part_sequential_learning_dedup_and_cli_video_dir(self) -> None:
        base_map = _build_textured_base_map(320)
        mm_cfg = MinimapConfig()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vid_dir = tmp / 'videos'
            vid_dir.mkdir(parents=True, exist_ok=True)
            empty_dir = tmp / 'empty_videos'
            empty_dir.mkdir(parents=True, exist_ok=True)

            # 上集视频：角色从 (100, 165) 走到 (142, 165)，含独有点 x=109 与交界重叠点 x=133
            up_frames = []
            for i in range(15):
                wx = 100.0 + i * 3.0
                orb = i in (2, 3, 10, 11)
                prompt = i in (2, 3, 10, 11)
                up_frames.append(_render_frame(base_map, wx, 165.0, mm_cfg, with_starlight_orb=orb, with_prompt=prompt))
            part1 = vid_dir / '01_starlight_up.mp4'
            _write_mp4(part1, up_frames, fps=10.0)

            # 下集视频：角色从交界处 (130, 165) 走到 (172, 165)，交界点 x=133 仅出 F 提示（无特定颜色仍归类 starlight_pursuit），
            # 并在后段出现独有点 x=160
            down_frames = []
            for i in range(15):
                wx = 130.0 + i * 3.0
                orb = i in (9, 10)
                prompt = i in (1, 2, 9, 10)
                down_frames.append(_render_frame(base_map, wx, 165.0, mm_cfg, with_starlight_orb=orb, with_prompt=prompt))
            part2 = vid_dir / '02_starlight_down.mp4'
            _write_mp4(part2, down_frames, fps=10.0)

            # 1. 直接验证 OpenWorldVideoLearner.learn_from_videos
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

            db_path = tmp / 'multi.db'
            export_json = tmp / 'learned_world.json'
            terrain_json = tmp / 'terrain.json'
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
                        target_materials=('starlight_pursuit',),
                        merge_radius=8.0,
                    ),
                )
                report = learner.learn_from_videos(
                    [part1, part2],
                    export_json_path=export_json,
                    terrain_json_path=terrain_json,
                )

                self.assertEqual(report.video_count, 2)
                self.assertEqual(report.total_video_frames, 30)
                self.assertGreaterEqual(report.total_pickup_events_confirmed, 4)
                # 上集 2 点 + 下集 2 点，其中交界处重叠合并 -> 最终 3 个独立节点，且至少 1 次去重合并
                self.assertEqual(report.new_resource_nodes, 3)
                self.assertGreaterEqual(report.merged_duplicate_observations, 1)
                self.assertEqual(report.total_db_resource_nodes, 3)
                self.assertGreaterEqual(report.cumulative_road_cells, 7)

                # 上下两集各自独有的轨迹栅格均应保留为 ROAD
                cell_up = terrain.world_to_grid(WorldCoord('wishfield', 105.0, 165.0))
                cell_down = terrain.world_to_grid(WorldCoord('wishfield', 165.0, 165.0))
                self.assertEqual(terrain.get_cell_terrain(cell_up[0], cell_up[1]), TerrainType.ROAD)
                self.assertEqual(terrain.get_cell_terrain(cell_down[0], cell_down[1]), TerrainType.ROAD)

                # 验证导出 JSON 包含全部 3 个独立节点且均为 starlight_pursuit
                self.assertTrue(export_json.is_file())
                self.assertTrue(terrain_json.is_file())
                exported = json.loads(export_json.read_text(encoding='utf-8'))
                self.assertEqual(len(exported['resources']), 3)
                self.assertTrue(all(r['material_type'] == 'starlight_pursuit' for r in exported['resources']))
                self.assertTrue(any(r['observations'] >= 2 for r in exported['resources']))

            # 2. 验证 tools/learn_from_video.py --video-dir CLI 批量学习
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
                    str(REPO_ROOT / 'tools' / 'learn_from_video.py'),
                    '--video-dir',
                    str(vid_dir),
                    '--materials',
                    'starlight_pursuit',
                    '--map-dir',
                    str(map_dir_tmp),
                    '--db',
                    str(tmp / 'cli_multi.db'),
                    '--export-json',
                    str(tmp / 'cli_multi.json'),
                    '--sample-fps',
                    '10.0',
                    '--merge-radius',
                    '8.0',
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f'CLI --video-dir 失败: stderr={proc.stderr}')
            cli_data = json.loads(proc.stdout)
            self.assertEqual(cli_data['video_count'], 2)
            self.assertEqual(cli_data['new_resource_nodes'], 3)
            self.assertGreaterEqual(cli_data['merged_duplicate_observations'], 1)

            # 3. 空目录安全退出（退出码 0，不报错）
            proc_empty = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / 'tools' / 'learn_from_video.py'),
                    '--video-dir',
                    str(empty_dir),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=15,
            )
            self.assertEqual(proc_empty.returncode, 0, proc_empty.stderr)
            empty_out = json.loads(proc_empty.stdout)
            self.assertEqual(empty_out['status'], 'no_videos_found')


class CameraMotionBoundsRegressionTest(unittest.TestCase):
    """P6-02-FIX 回归测试：光流终点位于边界 (h - 0.1 四舍五入为 h) 或图像外/非有限值时不抛 IndexError。"""

    def test_edge_and_out_of_bounds_optical_flow_points_are_safely_filtered(self) -> None:
        h, w = 106, 106
        prev_gray = np.full((h, w), 120, dtype=np.uint8)
        curr_gray = np.full((h, w), 120, dtype=np.uint8)
        valid_mask = np.full((h, w), 255, dtype=np.uint8)

        # 10 个有效内部点（稳定平移 dx=+2.0, dy=-1.0）+ 5 个边界/越界/非有限异常点
        valid_src = np.array(
            [[20 + i * 6.0, 20 + (i % 4) * 15.0] for i in range(10)],
            dtype=np.float32,
        )
        valid_dst = valid_src + np.array([2.0, -1.0], dtype=np.float32)

        bad_src = np.array(
            [
                [50.0, 104.0],   # 跟踪后 y = 105.9 -> round 为 106（原 Bug 复现点）
                [104.0, 50.0],   # 跟踪后 x = 105.8 -> round 为 106
                [1.0, 50.0],     # 跟踪后 x = -0.8 -> 负越界
                [50.0, 50.0],    # 跟踪后 y = 120.0 -> 大幅越界
                [40.0, 40.0],    # 跟踪后 NaN
            ],
            dtype=np.float32,
        )
        bad_dst = np.array(
            [
                [50.0, 105.9],
                [105.8, 50.0],
                [-0.8, 50.0],
                [50.0, 120.0],
                [np.nan, 40.0],
            ],
            dtype=np.float32,
        )

        pts0 = np.vstack([valid_src, bad_src]).reshape(-1, 1, 2)
        pts1 = np.vstack([valid_dst, bad_dst]).reshape(-1, 1, 2)
        st_all_ok = np.ones((len(pts0), 1), dtype=np.uint8)
        err_zero = np.zeros((len(pts0), 1), dtype=np.float32)

        lk_returns = [
            (pts1, st_all_ok, err_zero),   # 前向光流
            (pts0, st_all_ok, err_zero),   # 后向光流（fb_err=0，强制全部进入边界过滤）
        ]

        estimator = MinimapMotionEstimator()
        with (
            mock.patch('core.vision.camera_motion.cv2.goodFeaturesToTrack', return_value=pts0),
            mock.patch('core.vision.camera_motion.cv2.calcOpticalFlowPyrLK', side_effect=lk_returns),
        ):
            res = estimator.estimate(prev_gray, curr_gray, prev_mask=valid_mask, curr_mask=valid_mask)

        self.assertTrue(res.ok, f'预期过滤越界点后正常估计运动，实际: {res}')
        self.assertEqual(res.num_tracked, 10, '5 个边界/越界/NaN 点必须被严格丢弃（不得 clip）')
        self.assertAlmostEqual(res.bg_dx_px, 2.0, delta=0.1)
        self.assertAlmostEqual(res.bg_dy_px, -1.0, delta=0.1)


if __name__ == '__main__':
    unittest.main()
