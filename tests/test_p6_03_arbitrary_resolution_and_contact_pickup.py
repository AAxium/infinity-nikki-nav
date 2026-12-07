"""P6-03 单元测试：任意分辨率与黑边自适应、小地图圆环定心/多尺度匹配与无 F 提示触碰采集学习。"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
import tempfile
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import (  # noqa: E402
    ConfidenceLevel,
    LocalizationDecision,
    PoseEstimate,
    RecoveryState,
    WorldCoord,
)
from core.input_ctrl import Win32MouseDriver  # noqa: E402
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
    ContactPickupTracker,
    FrameNormalizer,
    LocatorConfig,
    MapCoordinateTransform,
    MinimapConfig,
    MinimapLocator,
    MinimapPreprocessor,
    OpenWorldVideoLearner,
    VideoLearningConfig,
)

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


class P603PurityAstTest(unittest.TestCase):
    """AST 门禁：确保 core/、start_nav.py 与 tools/learn_from_video.py 零禁用依赖。"""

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


class FrameNormalizerAndMouseAdaptiveTest(unittest.TestCase):
    """任意分辨率（16:9/16:10/21:9/4:3）、黑边裁剪与鼠标参考画幅自适应测试。"""

    def test_fast_passthrough_and_multi_aspect_and_letterbox_crop(self) -> None:
        norm = FrameNormalizer()

        # 1. 标准 960×540 无黑边 -> 快速直通
        img_960 = np.full((540, 960, 3), 100, dtype=np.uint8)
        r_fast = norm.normalize(img_960)
        self.assertTrue(r_fast.was_fast_passthrough)
        self.assertEqual(r_fast.norm_size, (960, 540))

        # 2. 16:10 (1920×1200) -> 864×540；21:9 (2560×1080) -> 1280×540；4:3 (1440×1080) -> 720×540
        for (ow, oh), expected in (
            ((1920, 1200), (864, 540)),
            ((2560, 1080), (1280, 540)),
            ((1440, 1080), (720, 540)),
        ):
            img = np.full((oh, ow, 3), 110, dtype=np.uint8)
            r = norm.normalize(img)
            self.assertFalse(r.was_fast_passthrough)
            self.assertEqual(r.norm_size, expected)
            self.assertEqual(r.frame_bgr.shape[:2], (540, expected[0]))

        # 3. 带上下 100px 黑边的 1280×920 信箱帧 -> 自动裁黑边后等比归一至 960×540
        letterbox = np.zeros((920, 1280, 3), dtype=np.uint8)
        letterbox[100:820, :, :] = 120
        r_lb = norm.normalize(letterbox)
        self.assertEqual(r_lb.content_bbox, (0, 100, 1280, 820))
        self.assertEqual(r_lb.norm_size, (960, 540))
        ox, oy = r_lb.norm_to_orig(480.0, 270.0)
        self.assertAlmostEqual(ox, 640.0, delta=1.0)
        self.assertAlmostEqual(oy, 460.0, delta=1.0)

        # 4. 鼠标参考画幅自适应（21:9 ref_size=(1280, 540) 映射到 2560×1080 客户区中心）
        sx, sy = Win32MouseDriver.norm_to_screen(640.0, 270.0, (0, 0, 2560, 1080), ref_size=(1280, 540))
        self.assertEqual((sx, sy), (1280, 540))


class MinimapAutoCircleAndMultiscaleTest(unittest.TestCase):
    """小地图偏移圆环自动定心（适配 cy=82 真实录像）与多尺度模板匹配测试。"""

    def test_auto_detect_shifted_minimap_circle_and_multiscale_resync(self) -> None:
        # 构造纹理底图，并在 (90, 82) 绘制半径 51 的高对比圆形小地图（模拟真实教程录像 +22px Y 偏移）
        rng = np.random.default_rng(20261203)
        base = np.full((320, 320, 3), (70, 110, 80), dtype=np.uint8)
        for _ in range(120):
            cv2.circle(
                base,
                (int(rng.integers(15, 305)), int(rng.integers(15, 305))),
                int(rng.integers(5, 16)),
                (int(rng.integers(30, 230)), int(rng.integers(30, 230)), int(rng.integers(30, 230))),
                -1,
            )

        frame = np.full((540, 960, 3), (35, 40, 45), dtype=np.uint8)
        cx_true, cy_true, r_true = 90, 82, 51
        # 从底图 (160, 160) 抽取 102×102 贴到 (90, 82) 并画亮色外圈边框
        patch_src = base[160 - r_true:160 + r_true, 160 - r_true:160 + r_true]
        mask = np.zeros((2 * r_true, 2 * r_true), dtype=np.uint8)
        cv2.circle(mask, (r_true, r_true), r_true - 1, 255, -1)
        dst = frame[cy_true - r_true:cy_true + r_true, cx_true - r_true:cx_true + r_true]
        dst[mask > 0] = patch_src[mask > 0]
        cv2.circle(frame, (cx_true, cy_true), r_true, (230, 230, 230), 2)

        pre = MinimapPreprocessor(MinimapConfig(auto_detect_circle=True))
        mm_patch = pre.preprocess(frame)
        self.assertAlmostEqual(mm_patch.center_norm[0], cx_true, delta=4.0)
        self.assertAlmostEqual(mm_patch.center_norm[1], cy_true, delta=4.0)
        self.assertAlmostEqual(mm_patch.radius_px, r_true, delta=4.0)

        # 测试多尺度定位：将底图缩小为 0.70x，验证 multiscale_enabled=True 仍可正确重同步定位
        scaled_map = cv2.resize(base, (224, 224), interpolation=cv2.INTER_AREA)
        locator = MinimapLocator(
            region_map=scaled_map,
            transform=MapCoordinateTransform(region_id='wishfield', origin_px=(0.0, 0.0)),
            config=LocatorConfig(multiscale_enabled=True, resync_min_verify_score=0.55),
        )
        pose = locator.locate(mm_patch, timestamp_monotonic=1.0)
        self.assertIsNotNone(pose.coord)
        assert pose.coord is not None
        # 160 * 0.70 = 112.0
        self.assertAlmostEqual(pose.coord.x, 112.0, delta=6.0)
        self.assertAlmostEqual(pose.coord.y, 112.0, delta=6.0)


class ContactPickupWithoutFPromptTest(unittest.TestCase):
    """「星光的追寻」无 F 键提示触碰吸收事件检测与视频学习落库测试。"""

    def test_contact_pickup_without_f_prompt_anchors_starlight_pursuit(self) -> None:
        detector = CollectibleDetector.from_profiles_json(
            REPO_ROOT / 'configs' / 'collectible_profiles.json'
        )
        empty = np.full((540, 960, 3), (75, 85, 80), dtype=np.uint8)
        orb_near = empty.copy()
        # 实机校准的暖金白四芒星光球（BGR (220, 242, 255) -> HSV H~17, S~35, V~255），无 F 提示框
        cv2.circle(orb_near, (480, 285), 13, (220, 242, 255), -1)

        det_orb = detector.detect(orb_near, target_material='starlight_pursuit')
        self.assertTrue(det_orb.detected)
        self.assertFalse(det_orb.prompt_visible)
        self.assertEqual(det_orb.material_type, 'starlight_pursuit')

        tracker = ContactPickupTracker()
        s1 = tracker.update(det_orb, target_materials={'starlight_pursuit'})
        self.assertFalse(s1.triggered)
        s2 = tracker.update(detector.detect(empty), target_materials={'starlight_pursuit'})
        self.assertTrue(s2.triggered)
        self.assertEqual(s2.material_type, 'starlight_pursuit')

        # 端到端通过 OpenWorldVideoLearner 写入临时 WAL 数据库
        region = RegionDescriptor(
            region_id='wishfield',
            name='Wishfield Sim',
            base_map_path='',
            image_size=(320, 320),
            bounds=WorldBounds(0.0, 0.0, 320.0, 320.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        terrain = TerrainMap.create_passable_default(region, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)

        def _pose_fn(_frame: np.ndarray, ts: float):
            wx = 100.0 + ts * 10.0
            pose = PoseEstimate(
                coord=WorldCoord('wishfield', wx, 165.0),
                heading_deg=0.0,
                confidence_level=ConfidenceLevel.HIGH,
                score=0.95,
                source='sim',
                timestamp_monotonic=ts,
            )
            dec = LocalizationDecision(
                confidence_level=ConfidenceLevel.HIGH,
                confidence_score=0.95,
                recovery_state=RecoveryState.NORMAL_TRACKING,
                should_halt_movement=False,
                is_pose_trusted=True,
                recommended_action='CONTINUE',
            )
            return pose, dec

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / 'contact.db'
            with NavDatabase(db_path) as db:
                rm = ResourceManager(db)
                learner = OpenWorldVideoLearner(
                    resource_manager=rm,
                    terrain_map=terrain,
                    detector=detector,
                    pose_provider=_pose_fn,
                    config=VideoLearningConfig(
                        region_id='wishfield',
                        target_materials=('starlight_pursuit',),
                        merge_radius=5.0,
                    ),
                )
                frames = [(0.0, empty), (0.2, orb_near), (0.4, orb_near), (0.6, empty), (0.8, empty)]
                rep = learner.learn_from_frames(frames)
                self.assertEqual(rep.pickup_events_confirmed, 0)
                self.assertGreaterEqual(rep.contact_pickups_confirmed, 1)
                self.assertEqual(rep.learned_resource_nodes, 1)
                nodes = rm.query_nodes(region_id='wishfield')
                self.assertEqual(len(nodes), 1)
                self.assertEqual(nodes[0].material_type, 'starlight_pursuit')


if __name__ == '__main__':
    unittest.main()
