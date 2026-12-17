"""Batch 2 P1 regression tests for P1-1, P1-2, and P1-8 (vision performance & robustness).

Covers:
  1. AST purity guard: zero forbidden imports (`ok`, `pynput`, `PySide6`, `shiboken6`).
  2. P1-1: Streaming frame generator in `OpenWorldVideoLearner.learn_from_video()` (no RAM list buffering),
     single normalization shared between `_localize()` and `detect()`, zero redundant resize on 960x540,
     and ROI-union-only `BGR2HSV` in `CollectibleDetector.detect()`.
  3. P1-2: `MinimapLocator` Stage B3 coarse-to-fine pyramid accuracy & coarse map usage, Stage B1
     `decompose_partial_affine` rotation/scale validation & recovered-scale verification, and optical
     flow gated behind Stage A eligibility.
  4. P1-8: `FrameNormalizer` zero-cvtColor fast passthrough & dark-sky protection (symmetric low-variance
     bars required), `MinimapPreprocessor.reset()` wired into `VisionPipeline.reset()` + spurious circle
     rejection & re-acquisition, and `digit_reader.py` 2D grayscale safety, speck filtering, label
     isolation, 540p small glyph support, and cached `_bank_energy()`.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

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
    FrameNormalizer,
    LocatorConfig,
    MapCoordinateTransform,
    MinimapConfig,
    MinimapLocator,
    MinimapPreprocessor,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VisionPipeline,
)
from core.vision.digit_reader import _bank_energy, read_digits  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_textured_map(w: int, h: int, seed: int = 2026) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = np.full((h, w, 3), (110, 140, 110), dtype=np.uint8)
    for _ in range(240):
        cx = int(rng.integers(20, w - 20))
        cy = int(rng.integers(20, h - 20))
        rx = int(rng.integers(8, 34))
        ry = int(rng.integers(8, 34))
        col = (
            int(rng.integers(45, 200)),
            int(rng.integers(50, 205)),
            int(rng.integers(45, 200)),
        )
        cv2.ellipse(base, (cx, cy), (rx, ry), float(rng.integers(0, 180)), 0, 360, col, -1)
    for _ in range(85):
        p1 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        p2 = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        cv2.line(base, p1, p2, (205, 210, 190), 2)
    return base


def _embed_minimap_circle(
    base_map: np.ndarray,
    map_cx: int,
    map_cy: int,
    *,
    scale_factor: float = 1.0,
    mm_cx: int = 90,
    mm_cy: int = 82,
    mm_r: int = 51,
) -> np.ndarray:
    frame = np.full((540, 960, 3), (40, 45, 50), dtype=np.uint8)
    half_map = max(8, int(round(mm_r * scale_factor)))
    crop = base_map[map_cy - half_map : map_cy + half_map, map_cx - half_map : map_cx + half_map]
    zoomed = cv2.resize(crop, (mm_r * 2, mm_r * 2), interpolation=cv2.INTER_LINEAR)
    yy, xx = np.ogrid[: mm_r * 2, : mm_r * 2]
    in_circle = (xx - mm_r) ** 2 + (yy - mm_r) ** 2 <= (mm_r - 1) ** 2
    roi = frame[mm_cy - mm_r : mm_cy + mm_r, mm_cx - mm_r : mm_cx + mm_r]
    roi[in_circle] = zoomed[in_circle]
    cv2.circle(frame, (mm_cx, mm_cy), mm_r, (230, 230, 230), 2)
    return frame


class TestP1VisionAstPurity(unittest.TestCase):
    """AST zero forbidden imports guard across core/ and this test module."""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py'))) + [Path(__file__).resolve()]
        violations = []
        for path in targets:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split('.')[0] in FORBIDDEN_ROOTS:
                            violations.append((str(path.relative_to(REPO_ROOT)), node.lineno, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split('.')[0] in FORBIDDEN_ROOTS:
                        violations.append((str(path.relative_to(REPO_ROOT)), node.lineno, node.module))
        self.assertEqual([], violations, f'Forbidden imports found: {violations}')


class TestP11StreamingAndRoiHsv(unittest.TestCase):
    """P1-1: Streaming video generator, single shared normalization, and ROI-union HSV."""

    def test_learn_from_video_streams_frames_via_generator_not_list(self) -> None:
        base_map = _make_textured_map(320, 320, seed=111)
        reg = RegionDescriptor(
            'wishfield', 'wishfield', '', (320, 320),
            WorldBounds(0.0, 0.0, 320.0, 320.0),
            CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        tmap = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
        vp = VisionPipeline(
            region_map=base_map,
            transform=MapCoordinateTransform(region_id='wishfield', origin_px=(0.0, 0.0)),
            minimap_config=MinimapConfig(center_norm=(90.0, 82.0), radius_px=51, auto_detect_circle=False),
        )

        with tempfile.TemporaryDirectory() as td:
            video_path = Path(td) / 'stream_test.mp4'
            writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*'mp4v'), 10.0, (960, 540))
            self.assertTrue(writer.isOpened())
            try:
                for i in range(12):
                    writer.write(_embed_minimap_circle(base_map, 140 + i * 2, 160, scale_factor=1.0))
            finally:
                writer.release()

            seen_types = []
            with NavDatabase(':memory:') as db:
                rm = ResourceManager(db)
                learner = OpenWorldVideoLearner(
                    resource_manager=rm,
                    terrain_map=tmap,
                    detector=CollectibleDetector(),
                    vision_pipeline=vp,
                    config=VideoLearningConfig(region_id='wishfield', sample_fps=2.5),  # stride = 4 -> 3 sampled
                )
                orig_learn_frames = learner.learn_from_frames

                def _spy_learn_frames(frames, **kwargs):
                    seen_types.append((type(frames), inspect.isgenerator(frames)))
                    return orig_learn_frames(frames, **kwargs)

                with mock.patch.object(learner, 'learn_from_frames', side_effect=_spy_learn_frames):
                    rep = learner.learn_from_video(video_path)

            self.assertEqual(len(seen_types), 1)
            self.assertTrue(seen_types[0][1], f'Expected generator stream, got {seen_types[0][0]}')
            self.assertEqual(rep.total_video_frames, 12)
            self.assertEqual(rep.sampled_frames, 3)

    def test_video_learner_normalizes_once_and_detector_avoids_redundant_resize(self) -> None:
        base_map = _make_textured_map(320, 320, seed=112)
        reg = RegionDescriptor(
            'wishfield', 'wishfield', '', (320, 320),
            WorldBounds(0.0, 0.0, 320.0, 320.0),
            CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        tmap = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
        vp = VisionPipeline(
            region_map=base_map,
            transform=MapCoordinateTransform(region_id='wishfield', origin_px=(0.0, 0.0)),
            minimap_config=MinimapConfig(center_norm=(90.0, 82.0), radius_px=51, auto_detect_circle=False),
        )
        detector = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')

        # 1080p frame with a starlight_pursuit orb at center (960, 620) -> norm (480, 310)
        f540 = _embed_minimap_circle(base_map, 160, 160, scale_factor=1.0)
        f1080 = cv2.resize(f540, (1920, 1080), interpolation=cv2.INTER_LINEAR)
        cv2.circle(f1080, (960, 620), 22, (220, 242, 255), -1)

        det_input_shapes = []
        det_resizes = 0
        orig_detect = detector.detect

        def _spy_detect(frame_in, *args, **kwargs):
            nonlocal det_resizes
            det_input_shapes.append(frame_in.shape[:2])
            with mock.patch('cv2.resize', wraps=cv2.resize) as spy_r:
                out = orig_detect(frame_in, *args, **kwargs)
                det_resizes += spy_r.call_count
            return out

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            learner = OpenWorldVideoLearner(
                resource_manager=rm,
                terrain_map=tmap,
                detector=detector,
                vision_pipeline=vp,
                config=VideoLearningConfig(region_id='wishfield', target_materials=('starlight_pursuit',)),
            )
            with (
                mock.patch.object(learner._normalizer, 'normalize', wraps=learner._normalizer.normalize) as spy_norm,
                mock.patch.object(detector, 'detect', side_effect=_spy_detect),
            ):
                rep = learner.learn_from_frames([(0.0, f1080), (0.5, f1080)])

        self.assertEqual(rep.sampled_frames, 2)
        self.assertEqual(spy_norm.call_count, 2, 'Should normalize exactly once per frame')
        self.assertEqual(det_input_shapes, [(540, 960), (540, 960)], 'Detector must receive shared 960x540 frame')
        self.assertEqual(det_resizes, 0, 'Detector should perform 0 resizes when given 960x540 frame')

    def test_collectible_detector_converts_only_roi_union_to_hsv(self) -> None:
        detector = CollectibleDetector()
        frame = np.full((540, 960, 3), (95, 125, 100), dtype=np.uint8)
        # Stardust at (480, 310) + F prompt box inside prompt_roi_norm
        cv2.circle(frame, (480, 310), 14, (240, 75, 245), -1)
        cv2.rectangle(frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(frame, (622, 287), (678, 298), (242, 242, 242), -1)

        hsv_shapes = []
        orig_cvt = cv2.cvtColor

        def _spy_cvt(src, code, *args, **kwargs):
            if code == cv2.COLOR_BGR2HSV:
                hsv_shapes.append(src.shape[:2])
            return orig_cvt(src, code, *args, **kwargs)

        with mock.patch('core.vision.collectible_detector.cv2.cvtColor', side_effect=_spy_cvt):
            det = detector.detect(frame, target_material='stardust')
            det_black = detector.detect(np.zeros((540, 960, 3), dtype=np.uint8))

        self.assertTrue(det.detected)
        self.assertTrue(det.prompt_visible)
        self.assertEqual(det.material_type, 'stardust')
        assert det.center_norm is not None
        self.assertAlmostEqual(det.center_norm[0], 480.0, delta=4.0)
        self.assertAlmostEqual(det.center_norm[1], 310.0, delta=4.0)
        self.assertFalse(det_black.detected)

        # Only 1 BGR2HSV call (skipped on black screen) and strictly ROI union (305 x 550), never full (540 x 960)
        self.assertEqual(len(hsv_shapes), 1)
        self.assertEqual(hsv_shapes[0], (455 - 150, 770 - 220))


class TestP12MinimapLocatorPerfAndAffine(unittest.TestCase):
    """P1-2: Coarse-to-fine B3 pyramid, B1 affine validation + scale verify, and gated optical flow."""

    def test_stage_b3_coarse_to_fine_pyramid_accuracy_across_scales(self) -> None:
        factors = (0.14, 0.16, 0.20, 0.26, 0.34, 0.48, 0.70, 1.0)
        pre = MinimapPreprocessor(MinimapConfig(center_norm=(90.0, 82.0), radius_px=51, auto_detect_circle=False))

        for (mw, mh), (tx, ty), sf in (
            ((1024, 1024), (512, 512), 0.20),
            ((1200, 900), (600, 450), 0.70),
        ):
            with self.subTest(size=(mw, mh), scale=sf):
                bmap = _make_textured_map(mw, mh, seed=202)
                frame = _embed_minimap_circle(bmap, tx, ty, scale_factor=sf)
                patch = pre.preprocess(frame)
                loc = MinimapLocator(
                    region_map=bmap,
                    transform=MapCoordinateTransform(region_id='test', origin_px=(0.0, 0.0)),
                    config=LocatorConfig(
                        multiscale_enabled=True,
                        multiscale_factors=factors,
                        min_multiscale_tpl_px=14,
                    ),
                )
                pose = loc.locate(patch, timestamp_monotonic=1.0)
                self.assertIsNotNone(pose.coord)
                assert pose.coord is not None
                self.assertAlmostEqual(pose.coord.x, tx, delta=4.0)
                self.assertAlmostEqual(pose.coord.y, ty, delta=4.0)
                self.assertAlmostEqual(loc.locked_scale, sf, delta=0.05)
                self.assertIsNotNone(loc._map_coarse)

    def test_stage_b1_rejects_rotated_affine_and_verifies_recovered_scale(self) -> None:
        base_map = _make_textured_map(400, 400, seed=203)
        scaled_map = cv2.resize(base_map, (280, 280), interpolation=cv2.INTER_AREA)  # 0.70x
        pre = MinimapPreprocessor(MinimapConfig(center_norm=(90.0, 82.0), radius_px=51, auto_detect_circle=False))
        frame = _embed_minimap_circle(base_map, 200, 200, scale_factor=1.0)
        patch = pre.preprocess(frame)

        # 1. Bogus 45-degree rotated affine must be rejected before verification
        loc_rot = MinimapLocator(
            region_map=base_map,
            transform=MapCoordinateTransform(region_id='r1', origin_px=(0.0, 0.0)),
            config=LocatorConfig(multiscale_enabled=False),
        )
        theta = np.deg2rad(45.0)
        bogus_M = np.array(
            [[np.cos(theta), -np.sin(theta), 180.0], [np.sin(theta), np.cos(theta), 180.0]],
            dtype=np.float64,
        )
        inliers_all = np.ones((20, 1), dtype=np.uint8)
        b1_verify_calls = []
        orig_local = loc_rot._local_template_match

        def _spy_local(p, cx, cy, search_radius, scale=None):
            if search_radius == 8:  # Stage B1 uses search_radius=8
                b1_verify_calls.append((cx, cy, scale))
            return orig_local(p, cx, cy, search_radius, scale=scale)

        with (
            mock.patch('core.vision.minimap_locator.cv2.estimateAffinePartial2D', return_value=(bogus_M, inliers_all)),
            mock.patch.object(loc_rot, '_local_template_match', side_effect=_spy_local),
        ):
            loc_rot._global_resync(patch)
        self.assertEqual(b1_verify_calls, [], 'Stage B1 must reject 45-deg rotated affine before template verification')

        # 2. Valid 0.70x affine must pass scale=0.70 (not hardcoded 1.0) into verification and lock scale
        loc_sc = MinimapLocator(
            region_map=scaled_map,
            transform=MapCoordinateTransform(region_id='r1', origin_px=(0.0, 0.0)),
            config=LocatorConfig(multiscale_enabled=True, multiscale_factors=(0.55, 0.70, 1.0)),
        )
        # Patch center is (r-0.5, r-0.5) = (50.5, 50.5) -> maps to (200*0.70, 200*0.70) = (140, 140)
        valid_M = np.array(
            [[0.70, 0.0, 140.0 - 0.70 * 50.5], [0.0, 0.70, 140.0 - 0.70 * 50.5]],
            dtype=np.float64,
        )
        # Construct deterministic dummy keypoints/descriptors so B1 reaches estimateAffinePartial2D
        dummy_kp = [cv2.KeyPoint(float(10 + i), float(10 + i), 10.0) for i in range(16)]
        dummy_desc = np.zeros((16, 32), dtype=np.uint8)
        dummy_matches = [[cv2.DMatch(i, i, 5.0), cv2.DMatch(i, (i + 1) % 16, 50.0)] for i in range(16)]
        fake_det = mock.Mock()
        fake_det.detectAndCompute.return_value = (dummy_kp, dummy_desc)
        fake_matcher = mock.Mock()
        fake_matcher.knnMatch.return_value = dummy_matches
        loc_sc._map_kp = dummy_kp
        loc_sc._map_desc = dummy_desc

        b1_scales = []
        orig_local_sc = loc_sc._local_template_match

        def _spy_local_sc(p, cx, cy, search_radius, scale=None):
            if search_radius == 8:
                b1_scales.append(scale)
            return orig_local_sc(p, cx, cy, search_radius, scale=scale)

        with (
            mock.patch.object(loc_sc, '_build_detector', return_value=fake_det),
            mock.patch('core.vision.minimap_locator.cv2.BFMatcher', return_value=fake_matcher),
            mock.patch(
                'core.vision.minimap_locator.cv2.estimateAffinePartial2D',
                return_value=(valid_M, np.ones((16, 1), dtype=np.uint8)),
            ),
            mock.patch.object(loc_sc, '_local_template_match', side_effect=_spy_local_sc),
        ):
            bx, by, bscore, _ = loc_sc._global_resync(patch)

        self.assertIsNotNone(bx)
        self.assertTrue(b1_scales, 'Expected Stage B1 verification call')
        self.assertAlmostEqual(b1_scales[0], 0.70, delta=0.01)
        self.assertAlmostEqual(loc_sc.locked_scale, 0.70, delta=0.01)
        self.assertAlmostEqual(bx, 140.0, delta=3.0)
        self.assertAlmostEqual(by, 140.0, delta=3.0)

    def test_optical_flow_skipped_when_stage_a_bypassed(self) -> None:
        base_map = _make_textured_map(360, 360, seed=204)
        pre = MinimapPreprocessor(MinimapConfig(center_norm=(90.0, 82.0), radius_px=51, auto_detect_circle=False))
        p1 = pre.preprocess(_embed_minimap_circle(base_map, 160, 160))
        p2 = pre.preprocess(_embed_minimap_circle(base_map, 163, 160))
        loc = MinimapLocator(base_map, config=LocatorConfig(max_consecutive_misses=3))

        with mock.patch.object(loc.motion_estimator, 'estimate', wraps=loc.motion_estimator.estimate) as spy_flow:
            # 1. Cold start (Stage A bypassed) -> 0 optical flow calls
            loc.locate(p1, timestamp_monotonic=1.0)
            self.assertEqual(spy_flow.call_count, 0)

            # 2. Stage A tracking frame -> 1 optical flow call
            loc.locate(p2, timestamp_monotonic=1.2)
            self.assertEqual(spy_flow.call_count, 1)

            # 3. Forced resync after max_consecutive_misses (Stage A bypassed) -> 0 new optical flow calls
            loc._consecutive_misses = loc.config.max_consecutive_misses
            loc.locate(p2, timestamp_monotonic=1.4)
            self.assertEqual(spy_flow.call_count, 1)


class TestP18NormalizationCircleResetAndDigitReader(unittest.TestCase):
    """P1-8: FrameNormalizer dark-sky/passthrough, MinimapPreprocessor reset/consensus, digit_reader."""

    def test_frame_normalizer_skips_dark_sky_crop_and_zero_cvtcolor_passthrough(self) -> None:
        norm = FrameNormalizer()

        # 1. Standard 960x540 clean frame -> fast passthrough with 0 cvtColor calls
        clean_540 = np.full((540, 960, 3), 100, dtype=np.uint8)
        with mock.patch('core.vision.frame_normalizer.cv2.cvtColor', wraps=cv2.cvtColor) as spy_cvt:
            r_fast = norm.normalize(clean_540)
        self.assertTrue(r_fast.was_fast_passthrough)
        self.assertEqual(r_fast.norm_size, (960, 540))
        self.assertEqual(spy_cvt.call_count, 0)

        # 2. 1080p dark-sky frame (top rows 0..120 brightness 10, bottom normal scene) -> MUST NOT crop
        dark_sky = np.full((1080, 1920, 3), 90, dtype=np.uint8)
        dark_sky[:120, :, :] = 10
        r_sky = norm.normalize(dark_sky)
        self.assertEqual(r_sky.content_bbox, (0, 0, 1920, 1080))
        self.assertEqual(r_sky.norm_size, (960, 540))
        self.assertAlmostEqual(r_sky.scale_factor, 0.5, places=6)

        # 3. 1080p textured dark sky top + dark ground bottom (std >= 2.0) -> MUST NOT crop
        rng = np.random.default_rng(18)
        dark_textured = np.full((1080, 1920, 3), 100, dtype=np.uint8)
        dark_textured[:100, :, :] = rng.integers(2, 16, size=(100, 1920, 3), dtype=np.uint8)
        dark_textured[980:, :, :] = rng.integers(2, 16, size=(100, 1920, 3), dtype=np.uint8)
        r_tex = norm.normalize(dark_textured)
        self.assertEqual(r_tex.content_bbox, (0, 0, 1920, 1080))
        self.assertEqual(r_tex.norm_size, (960, 540))

        # 4. True symmetric pure-black letterbox (1280x920 with 100px top+bottom solid black bars) -> cropped!
        letterbox = np.zeros((920, 1280, 3), dtype=np.uint8)
        letterbox[100:820, :, :] = 120
        r_lb = norm.normalize(letterbox)
        self.assertEqual(r_lb.content_bbox, (0, 100, 1280, 820))
        self.assertEqual(r_lb.norm_size, (960, 540))

    def test_minimap_preprocessor_reset_spurious_rejection_and_reacquisition(self) -> None:
        base_map = _make_textured_map(320, 320, seed=181)
        pre = MinimapPreprocessor(MinimapConfig(auto_detect_circle=True))

        # 1. Flat solid spurious circle on an intro/menu screen -> must be rejected (not locked!)
        flat_intro = np.full((540, 960, 3), (30, 30, 30), dtype=np.uint8)
        cv2.circle(flat_intro, (150, 125), 42, (110, 110, 110), -1)
        cv2.circle(flat_intro, (150, 125), 42, (240, 240, 240), 2)
        pre.preprocess(flat_intro)
        self.assertIsNone(pre._cached_circle, 'Flat/solid intro circle must not lock _cached_circle')

        # 2. Textured spurious circle for 2 frames locks _cached_circle, then 3 real gameplay frames re-acquire!
        spurious_textured = _embed_minimap_circle(base_map, 160, 160, mm_cx=150, mm_cy=125, mm_r=42)
        real_gameplay = _embed_minimap_circle(base_map, 160, 160, mm_cx=90, mm_cy=82, mm_r=51)

        pre.preprocess(spurious_textured)
        pre.preprocess(spurious_textured)
        self.assertIsNotNone(pre._cached_circle)
        assert pre._cached_circle is not None
        self.assertAlmostEqual(pre._cached_circle[0], 150.0, delta=6.0)

        # Feed 3 consistent gameplay frames -> must re-acquire real minimap at (90, 82, r=51)
        last_patch = None
        for _ in range(3):
            last_patch = pre.preprocess(real_gameplay)
        assert last_patch is not None
        self.assertAlmostEqual(last_patch.center_norm[0], 90.0, delta=5.0)
        self.assertAlmostEqual(last_patch.center_norm[1], 82.0, delta=5.0)
        self.assertAlmostEqual(last_patch.radius_px, 51, delta=5)

        # 3. VisionPipeline.reset() must clear preprocessor._cached_circle
        pipe = VisionPipeline(region_map=base_map, preprocessor=pre)
        self.assertIsNotNone(pipe.preprocessor._cached_circle)
        pipe.reset()
        self.assertIsNone(pipe.preprocessor._cached_circle)

    def test_digit_reader_2d_specks_isolation_540p_and_cached_energy(self) -> None:
        try:
            font24 = ImageFont.truetype('segoeui.ttf', 24)
            font12 = ImageFont.truetype('segoeui.ttf', 12)
        except OSError:
            font24 = ImageFont.load_default(size=24)
            font12 = ImageFont.load_default(size=12)

        # 1. 1080p 24pt clean, 2D grayscale, and +1px / +2px noise specks
        im24 = Image.new('L', (120, 60), 20)
        ImageDraw.Draw(im24).text((18, 14), '100', fill=245, font=font24)
        gray24 = np.asarray(im24)
        bgr24 = cv2.cvtColor(gray24, cv2.COLOR_GRAY2BGR)
        speck24 = bgr24.copy()
        speck24[4, 6] = (255, 255, 255)      # 1px speck
        speck24[50, 90:92] = (255, 255, 255) # 2px speck

        self.assertEqual(read_digits(bgr24), '100')
        self.assertEqual(read_digits(gray24), '100')
        self.assertEqual(read_digits(speck24), '100')

        # 2. 540p 12pt small glyphs (h ~ 9px, previously rejected by h < 10)
        im12 = Image.new('L', (80, 40), 20)
        ImageDraw.Draw(im12).text((12, 8), '100', fill=245, font=font12)
        gray12 = np.asarray(im12)
        self.assertEqual(read_digits(cv2.cvtColor(gray12, cv2.COLOR_GRAY2BGR)), '100')
        self.assertEqual(read_digits(gray12), '100')

        # 3. Connected-component label isolation: 1px speck placed INSIDE a digit's bbox corner
        iso = bgr24.copy()
        # Find first digit bbox and put a 1px detached speck at its bottom-left bbox corner
        _, m = cv2.threshold(gray24, 0, 255, cv2.THRESH_OTSU)
        _, _, stats, _ = cv2.connectedComponentsWithStats(m)
        self.assertGreater(len(stats), 1)
        x0, y0, w0, h0, _ = stats[1].tolist()
        # Place detached 1px speck near top-left outside stroke
        iso[max(1, y0), max(1, x0)] = (255, 255, 255)
        self.assertEqual(read_digits(iso), '100')

        # 4. _bank_energy is cached (hits increase across calls)
        hits_before = _bank_energy.cache_info().hits
        self.assertEqual(read_digits(bgr24), '100')
        self.assertGreater(_bank_energy.cache_info().hits, hits_before)

        # 5. Abstention still rejects non-decimal text
        for bad in ('-1', '3.5', 'X', ''):
            canvas = np.zeros((72, 260, 3), np.uint8)
            cv2.putText(canvas, bad, (12, 52), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3, cv2.LINE_AA)
            self.assertIsNone(read_digits(canvas), f'Should abstain on {bad!r}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
