"""Batch 1 P0 regression tests for P0-4, P0-6, and P0-7 (vision / mapping / audit fixes).

Covers:
  1. AST purity guard: zero forbidden imports (`ok`, `pynput`, `PySide6`, `shiboken6`).
  2. P0-4: Unified `RegionRegistry.from_region_manifest()` & `from_legacy_manifest()` origin/scale,
     Unicode-safe map image loading (`region.py` & `minimap_locator.py`), `MapCoordinateTransform.from_region()`,
     `visualize_learned_world.py` ROAD extraction (`terrain_grid`, `region.bounds`, `val == 0` / `'ROAD'`),
     and per-region ROAD corridor export in `OpenWorldVideoLearner`.
  3. P0-6: `VisionPipeline` `CRITICAL_LOST` short-circuit (0 wasted locates), elimination of duplicate
     same-frame `_global_resync()` calls, non-double-counted MEDIUM resync retries, and
     `OpenWorldVideoLearner` recovery after single-region `CRITICAL_LOST` cooldown & multi-region probing.
  4. P0-7: `CollectibleDetector.detect(target_materials=...)` preventing `blossoms` shadowing of
     `starlight_pursuit`, `v_score` normalization fixing `min_v_peak=242` ceiling, and end-to-end
     `OpenWorldVideoLearner` filtering without spurious contact pickups.
"""
from __future__ import annotations

import ast
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import (  # noqa: E402
    ConfidenceLevel,
    FramePacket,
    HeadingEstimate,
    MinimapPatch,
    PoseEstimate,
    RecoveryState,
    WorldCoord,
)
from core.mapping import (  # noqa: E402
    CoordinateTransform,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WorldBounds,
)
from core.resource import ResourceManager  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.vision import (  # noqa: E402
    CollectibleDetector,
    LocalizationRecoveryFSM,
    LocatorConfig,
    MapCoordinateTransform,
    MinimapConfig,
    MinimapLocator,
    OpenWorldVideoLearner,
    RecoveryConfig,
    VideoLearningConfig,
    VisionPipeline,
)
from tools.learn_from_video import run_learn_from_video_cli  # noqa: E402
from tools.visualize_learned_world import (  # noqa: E402
    AuditConfig,
    _extract_road_points_from_terrain_dict,
    audit_region_nodes,
    load_region_manifest_and_image,
    load_road_cells_for_region,
)

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _build_textured_map(w: int = 320, h: int = 320, seed: int = 20261216) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = np.full((h, w, 3), (75, 115, 85), dtype=np.uint8)
    for _ in range(120):
        cx = int(rng.integers(14, w - 14))
        cy = int(rng.integers(14, h - 14))
        r = int(rng.integers(4, 14))
        color = (
            int(rng.integers(55, 185)),
            int(rng.integers(60, 195)),
            int(rng.integers(55, 185)),
        )
        cv2.circle(base, (cx, cy), r, color, -1)
    for _ in range(45):
        p1 = (int(rng.integers(5, w - 5)), int(rng.integers(5, h - 5)))
        p2 = (int(rng.integers(5, w - 5)), int(rng.integers(5, h - 5)))
        cv2.line(base, p1, p2, (175, 165, 140), 2)
    return base


def _render_minimap_frame(
    base_map: np.ndarray,
    px: float,
    py: float,
    mm_cfg: MinimapConfig,
) -> np.ndarray:
    frame = np.full((540, 960, 3), (85, 110, 95), dtype=np.uint8)
    cx_mm = int(round(mm_cfg.center_norm[0]))
    cy_mm = int(round(mm_cfg.center_norm[1]))
    r_mm = int(mm_cfg.radius_px)
    ps = r_mm * 2
    x0 = int(round(px)) - r_mm
    y0 = int(round(py)) - r_mm
    patch = base_map[y0:y0 + ps, x0:x0 + ps].copy()
    mask = np.zeros((ps, ps), dtype=np.uint8)
    cv2.circle(mask, (r_mm, r_mm), r_mm - 1, 255, -1)
    pts = np.array(
        [[r_mm + 8, r_mm], [r_mm - 5, r_mm - 5], [r_mm - 2, r_mm], [r_mm - 5, r_mm + 5]],
        dtype=np.int32,
    )
    cv2.fillPoly(patch, [pts], (250, 250, 250))
    dst = frame[cy_mm - r_mm:cy_mm + r_mm, cx_mm - r_mm:cx_mm + r_mm]
    dst[mask > 0] = patch[mask > 0]
    return frame


def _wrap_packet(frame: np.ndarray, frame_id: int, ts: float) -> FramePacket:
    h, w = frame.shape[:2]
    return FramePacket(
        frame_id=frame_id,
        timestamp_monotonic=ts,
        raw_bgr=frame,
        norm_bgr=frame,
        raw_size=(w, h),
        client_rect=(0, 0, w, h),
        is_foreground=True,
    )


class TestP0VisionMapAstPurity(unittest.TestCase):
    """AST zero forbidden imports check for all touched vision/mapping/tool modules."""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py'))) + [
            REPO_ROOT / 'tools' / 'learn_from_video.py',
            REPO_ROOT / 'tools' / 'visualize_learned_world.py',
        ]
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


class TestP04RegionManifestAndRoadAudit(unittest.TestCase):
    """P0-4: Unified region manifest origin/scale, Unicode image loading, and ROAD audit schema."""

    def test_unified_modern_manifest_origin_scale_and_unicode_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Include non-ASCII Chinese characters in the Windows path
            maps_root = Path(td) / '中文地图资产'
            reg_dir = maps_root / 'stoneville'
            reg_dir.mkdir(parents=True)

            base_img = _build_textured_map(400, 300, seed=404)
            ok, enc = cv2.imencode('.png', base_img)
            self.assertTrue(ok)
            img_path = reg_dir / '_map-frame.png'
            enc.tofile(str(img_path))

            manifest_path = reg_dir / '_manifest.json'
            manifest_path.write_text(
                json.dumps(
                    {
                        'region_id': 'stoneville',
                        'width': 400,
                        'height': 300,
                        'world_width': 800,
                        'world_height': 600,
                        'origin': [200.0, 150.0],
                        'file': '_map-frame.png',
                    }
                ),
                encoding='utf-8',
            )

            reg_modern = RegionRegistry.from_region_manifest(manifest_path, region_id='stoneville')
            reg_legacy_compat = RegionRegistry.from_legacy_manifest(manifest_path, region_id='stoneville')

            for desc in (reg_modern, reg_legacy_compat):
                self.assertEqual(desc.region_id, 'stoneville')
                self.assertEqual(desc.image_size, (400, 300))
                self.assertTrue(desc.calibrated)
                self.assertAlmostEqual(desc.bounds.min_x, -400.0, places=6)
                self.assertAlmostEqual(desc.bounds.max_x, 400.0, places=6)
                self.assertAlmostEqual(desc.bounds.min_y, -300.0, places=6)
                self.assertAlmostEqual(desc.bounds.max_y, 300.0, places=6)
                # Origin pixel (200, 150) -> world (0, 0)
                w0 = desc.transform.pixel_to_world(200.0, 150.0, region_id='stoneville')
                self.assertAlmostEqual(w0.x, 0.0, places=6)
                self.assertAlmostEqual(w0.y, 0.0, places=6)
                # Pixel (250, 200) -> world (+100, +100) with scale_x=2.0, scale_y=2.0
                w1 = desc.transform.pixel_to_world(250.0, 200.0, region_id='stoneville')
                self.assertAlmostEqual(w1.x, 100.0, places=6)
                self.assertAlmostEqual(w1.y, 100.0, places=6)

            # MinimapLocator must also load non-ASCII Unicode image paths cleanly
            mct = MapCoordinateTransform.from_region(reg_modern)
            locator = MinimapLocator(region_map=img_path, transform=mct)
            self.assertEqual((locator.map_w, locator.map_h), (400, 300))

            # MapCoordinateTransform and visualize_learned_world must agree to 0.0 px
            vis_tf, vis_img, _ = load_region_manifest_and_image(maps_root, 'stoneville')
            self.assertEqual(vis_img.shape[:2], (300, 400))
            for px, py in ((200.0, 150.0), (250.0, 200.0), (50.0, 40.0), (380.0, 270.0)):
                wc = mct.pixel_to_world(px, py)
                rx, ry = vis_tf.world_to_pixel(wc)
                self.assertAlmostEqual(rx, px, places=3)
                self.assertAlmostEqual(ry, py, places=3)

    def test_legacy_star_sea_manifest_matches_between_region_and_visualizer(self) -> None:
        star_sea_manifest = REPO_ROOT / 'maps' / 'star_sea' / '_manifest.json'
        if not star_sea_manifest.is_file():
            self.skipTest('maps/star_sea/_manifest.json not present')
        desc = RegionRegistry.from_region_manifest(star_sea_manifest, region_id='star_sea')
        mct = MapCoordinateTransform.from_region(desc)
        vis_tf, _, _ = load_region_manifest_and_image(REPO_ROOT / 'maps', 'star_sea')

        # Legacy star_sea has no origin key -> both must align on (537.0, 373.0)
        wc = mct.pixel_to_world(500.0, 300.0)
        self.assertAlmostEqual(wc.x, -37.0, places=3)
        self.assertAlmostEqual(wc.y, -73.0, places=3)
        rx, ry = vis_tf.world_to_pixel(wc)
        self.assertAlmostEqual(rx, 500.0, places=3)
        self.assertAlmostEqual(ry, 300.0, places=3)

    def test_extract_road_points_reads_terrain_map_to_dict_and_road_enum_zero(self) -> None:
        tf = CoordinateTransform.from_origin_offset((100.0, 100.0), world_per_px=1.0)
        reg = RegionDescriptor(
            region_id='audit_reg',
            name='audit_reg',
            base_map_path='',
            image_size=(200, 200),
            bounds=WorldBounds.from_image_transform((200, 200), tf),
            transform=tf,
        )
        tmap = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
        expected_cells = [(2, 3), (5, 7), (10, 12)]
        for gx, gy in expected_cells:
            tmap.set_cell_terrain(gx, gy, TerrainType.ROAD)

        # Standard TerrainMap.to_dict() uses `terrain_grid`, `region.bounds`, and ROAD == 0
        pts = _extract_road_points_from_terrain_dict(tmap.to_dict())
        self.assertEqual(len(pts), 3, f'Expected 3 ROAD points, got {len(pts)}')
        expected_world = {
            (round(tmap.grid_to_world(gx, gy).x, 3), round(tmap.grid_to_world(gx, gy).y, 3))
            for gx, gy in expected_cells
        }
        got_world = {(round(x, 3), round(y, 3)) for x, y in pts}
        self.assertEqual(got_world, expected_world)

        # Legacy grid/bounds fallback must treat 0 and 'ROAD' as ROAD, NOT 1 (FLAT_GRASS) or False
        legacy_dict = {
            'grid': [[0, 1, False], ['ROAD', 2, 1]],
            'bounds': {'min_x': -10.0, 'min_y': -20.0},
            'cell_size_world': 10.0,
        }
        legacy_pts = _extract_road_points_from_terrain_dict(legacy_dict)
        self.assertEqual(legacy_pts, [(-5.0, -15.0), (-5.0, -5.0)])

    def test_video_learner_exports_per_region_road_cells_for_visualizer(self) -> None:
        tf = CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0)
        reg_a = RegionDescriptor('reg_a', 'reg_a', '', (200, 200), WorldBounds(0.0, 0.0, 200.0, 200.0), tf)
        reg_b = RegionDescriptor('reg_b', 'reg_b', '', (200, 200), WorldBounds(0.0, 0.0, 200.0, 200.0), tf)
        tm_a = TerrainMap.create_passable_default(reg_a, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
        tm_b = TerrainMap.create_passable_default(reg_b, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)

        seq = [
            ('reg_a', 40.0, 50.0),
            ('reg_a', 55.0, 50.0),
            ('reg_b', 80.0, 90.0),
            ('reg_b', 95.0, 90.0),
        ]
        idx_box = {'i': 0}

        def _pose_fn(_frame: np.ndarray, ts: float):
            rid, x, y = seq[idx_box['i']]
            idx_box['i'] += 1
            pose = PoseEstimate(
                coord=WorldCoord(rid, x, y),
                heading_deg=0.0,
                confidence_level=ConfidenceLevel.HIGH,
                score=0.95,
                source='sim',
                timestamp_monotonic=ts,
            )
            dec = LocalizationRecoveryFSM().step(pose, timestamp_monotonic=ts)
            return pose, dec

        blank = np.full((540, 960, 3), 90, dtype=np.uint8)
        frames = [(float(i) * 0.5, blank) for i in range(len(seq))]

        with tempfile.TemporaryDirectory() as td:
            export_path = Path(td) / 'learned_world.json'
            with NavDatabase(':memory:') as db:
                rm = ResourceManager(db)
                learner = OpenWorldVideoLearner(
                    resource_manager=rm,
                    terrain_map=tm_a,
                    detector=CollectibleDetector(),
                    pose_provider=_pose_fn,
                    region_terrains={'reg_a': tm_a, 'reg_b': tm_b},
                    config=VideoLearningConfig(region_id='reg_a'),
                )
                rep = learner.learn_from_frames(frames, export_json_path=export_path)
                self.assertGreater(rep.learned_road_cells, 0)

            exported = json.loads(export_path.read_text(encoding='utf-8'))
            self.assertEqual(exported['learned_road_cells'], rep.learned_road_cells)
            self.assertIn('region_terrains', exported)
            self.assertIn('reg_a', exported['region_terrains'])
            self.assertIn('reg_b', exported['region_terrains'])

            roads_a = load_road_cells_for_region('reg_a', learned_json=export_path)
            roads_b = load_road_cells_for_region('reg_b', learned_json=export_path)
            self.assertGreaterEqual(len(roads_a), 2)
            self.assertGreaterEqual(len(roads_b), 2)

            # audit_region_nodes must use real road_cells rather than node_cluster_fallback
            audit = audit_region_nodes(
                region_id='reg_a',
                nodes=[{'node_id': 'reg_a:starlight_pursuit:1111', 'x': 45.0, 'y': 50.0, 'observations': 1, 'confidence': 0.9}],
                transform=tf,
                base_bgr=_build_textured_map(200, 200, seed=11),
                road_points=roads_a,
                config=AuditConfig(),
            )
            self.assertEqual(audit['isolation_basis'], 'road_cells')
            self.assertEqual(audit['road_cells_count'], len(roads_a))
            self.assertEqual(audit['summary']['isolated_from_road'], 0)

    def test_learn_from_video_cli_uses_manifest_origin_and_scale_end_to_end(self) -> None:
        base_map = _build_textured_map(320, 320, seed=409)
        mm_cfg = MinimapConfig(center_norm=(90.1, 82.0), radius_px=51, auto_detect_circle=False)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            maps_root = tmp / 'maps'
            reg_dir = maps_root / 'custom_scaled'
            reg_dir.mkdir(parents=True)

            ok, enc = cv2.imencode('.png', base_map)
            self.assertTrue(ok)
            enc.tofile(str(reg_dir / '_map-frame.png'))
            # origin=[160, 160], world_width=640, world_height=640 -> scale=2.0 world/px
            (reg_dir / '_manifest.json').write_text(
                json.dumps(
                    {
                        'region_id': 'custom_scaled',
                        'width': 320,
                        'height': 320,
                        'world_width': 640,
                        'world_height': 640,
                        'origin': [160.0, 160.0],
                        'file': '_map-frame.png',
                    }
                ),
                encoding='utf-8',
            )

            video_path = tmp / 'walk.mp4'
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            writer = cv2.VideoWriter(str(video_path), fourcc, 10.0, (960, 540))
            self.assertTrue(writer.isOpened())
            try:
                for i in range(6):
                    frame = _render_minimap_frame(base_map, 160.0 + i * 3.0, 160.0, mm_cfg)
                    writer.write(frame)
            finally:
                writer.release()

            db_path = tmp / 'scaled.db'
            export_json = tmp / 'learned_world.json'
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = run_learn_from_video_cli(
                    [
                        '--video',
                        str(video_path),
                        '--region',
                        'custom_scaled',
                        '--maps-root',
                        str(maps_root),
                        '--db',
                        str(db_path),
                        '--export-json',
                        str(export_json),
                        '--sample-fps',
                        '10.0',
                    ]
                )
            self.assertEqual(rc, 0)
            rep = json.loads(buf.getvalue())
            self.assertGreaterEqual(rep['localized_frames'], 4)

            roads = load_road_cells_for_region('custom_scaled', learned_json=export_json)
            self.assertGreaterEqual(len(roads), 2)
            vis_tf, _, _ = load_region_manifest_and_image(maps_root, 'custom_scaled')
            # Under origin=[160,160], scale=2.0, pixels [160..175, 160] map to world x in [0..30], y near 0
            # (and project right back inside pixel [145..190, 145..175], never shifted by (537, 373)).
            for wx, wy in roads:
                self.assertGreaterEqual(wx, -30.0)
                self.assertLessEqual(wx, 60.0)
                self.assertGreaterEqual(wy, -30.0)
                self.assertLessEqual(wy, 30.0)
                px, py = vis_tf.world_to_pixel(WorldCoord('custom_scaled', wx, wy))
                self.assertGreaterEqual(px, 140.0)
                self.assertLessEqual(px, 195.0)
                self.assertGreaterEqual(py, 140.0)
                self.assertLessEqual(py, 180.0)


class TestP06CriticalLostAndDuplicateResync(unittest.TestCase):
    """P0-6: VisionPipeline CRITICAL_LOST short-circuit, single resync/frame, and video learner recovery."""

    def test_pipeline_short_circuits_critical_lost_and_avoids_duplicate_same_frame_resync(self) -> None:
        base_map = _build_textured_map(320, 320, seed=606)
        mm_cfg = MinimapConfig(auto_detect_circle=False)
        pipe = VisionPipeline(
            region_map=base_map,
            transform=MapCoordinateTransform(region_id='star_sea', origin_px=(0.0, 0.0)),
            minimap_config=mm_cfg,
            recovery_config=RecoveryConfig(
                resample_max_frames=2,
                feature_resync_max_attempts=2,
                map_check_cooldown_sec=0.0,
                map_check_max_retries=1,
            ),
        )

        # Unmatching noisy frame (not occluded, so locator executes _global_resync and fails)
        rng = np.random.default_rng(999)
        bad_frame = rng.integers(30, 180, size=(540, 960, 3), dtype=np.uint8)

        resync_per_frame = []
        orig_resync = pipe.locator._global_resync
        orig_locate = pipe.locator.locate
        locate_calls = 0

        def _counting_locate(*args, **kwargs):
            nonlocal locate_calls
            locate_calls += 1
            return orig_locate(*args, **kwargs)

        with (
            mock.patch.object(pipe.locator, 'locate', side_effect=_counting_locate),
            mock.patch.object(pipe.locator, '_global_resync', wraps=orig_resync) as spy_resync,
        ):
            # Drive through SHORT_RESAMPLE -> FEATURE_RESYNC -> MAP_CHECK_REQUESTED -> CRITICAL_LOST
            for idx in range(7):
                before = spy_resync.call_count
                res = pipe.process_frame(_wrap_packet(bad_frame, idx + 1, float(idx + 1)))
                delta = spy_resync.call_count - before
                resync_per_frame.append(delta)
                self.assertLessEqual(delta, 1, f'Frame {idx + 1} invoked _global_resync {delta} times (> 1)')

            self.assertEqual(pipe.recovery_fsm.state, RecoveryState.CRITICAL_LOST)
            locate_before_latched = locate_calls
            resync_before_latched = spy_resync.call_count

            # Next 3 frames while latched in CRITICAL_LOST must perform 0 locate() & 0 _global_resync() calls
            good_frame = _render_minimap_frame(base_map, 160.0, 160.0, mm_cfg)
            for k in range(3):
                res_latched = pipe.process_frame(_wrap_packet(good_frame, 20 + k, 20.0 + k))
                self.assertEqual(res_latched.decision.recovery_state, RecoveryState.CRITICAL_LOST)
                self.assertIsNone(res_latched.pose.coord)
                self.assertFalse(res_latched.decision.is_pose_trusted)
                self.assertTrue(res_latched.decision.should_halt_movement)

            self.assertEqual(locate_calls, locate_before_latched)
            self.assertEqual(spy_resync.call_count, resync_before_latched)

    def test_medium_resync_confirmation_does_not_double_increment_attempts(self) -> None:
        fsm = LocalizationRecoveryFSM(
            config=RecoveryConfig(resample_max_frames=1, feature_resync_max_attempts=2, map_check_max_retries=1)
        )
        lost_pose = PoseEstimate(
            coord=None,
            heading_deg=None,
            confidence_level=ConfidenceLevel.LOST,
            score=0.0,
            motion_consistent=False,
            tracking_mode='lost',
            timestamp_monotonic=1.0,
        )
        patch_ok = MinimapPatch(
            center_norm=(90.0, 60.0),
            radius_px=53,
            crop_bgr=np.zeros((106, 106, 3), dtype=np.uint8),
            crop_gray=np.zeros((106, 106), dtype=np.uint8),
            terrain_mask=np.full((106, 106), 255, dtype=np.uint8),
            ui_occluded_ratio=0.0,
            is_occluded=False,
        )
        fsm.step(lost_pose, timestamp_monotonic=1.0)  # SHORT_RESAMPLE
        d_resync = fsm.step(lost_pose, timestamp_monotonic=2.0)  # FEATURE_RESYNC attempt 1
        self.assertEqual(d_resync.recovery_state, RecoveryState.FEATURE_RESYNC)
        attempts_before = fsm._resync_attempts

        med_pose = PoseEstimate(
            coord=WorldCoord('star_sea', 10.0, 20.0),
            heading_deg=0.0,
            confidence_level=ConfidenceLevel.MEDIUM,
            score=0.56,
            raw_match_score=0.56,
            affine_inlier_ratio=0.80,
            motion_consistent=True,
            tracking_mode='resync',
            timestamp_monotonic=2.0,
        )
        d_confirm = fsm.step(
            med_pose,
            patch=patch_ok,
            heading=HeadingEstimate(heading_deg=0.0, heading_confidence=0.50),
            timestamp_monotonic=2.0,
            count_retry=False,
        )
        self.assertEqual(d_confirm.confidence_level, ConfidenceLevel.MEDIUM)
        self.assertEqual(d_confirm.recovery_state, RecoveryState.FEATURE_RESYNC)
        self.assertTrue(d_confirm.is_pose_trusted)
        self.assertTrue(d_confirm.should_halt_movement)
        self.assertEqual(fsm._resync_attempts, attempts_before)

    def test_video_learner_recovers_after_single_region_critical_lost_cooldown(self) -> None:
        base_map = _build_textured_map(320, 320, seed=607)
        mm_cfg = MinimapConfig(auto_detect_circle=False)
        reg = RegionDescriptor(
            region_id='star_sea',
            name='star_sea',
            base_map_path='',
            image_size=(320, 320),
            bounds=WorldBounds(0.0, 0.0, 320.0, 320.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        tmap = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
        vp = VisionPipeline(
            region_map=base_map,
            transform=MapCoordinateTransform(region_id='star_sea', origin_px=(0.0, 0.0)),
            minimap_config=mm_cfg,
        )

        # 9 non-matching cutscene frames spaced dt=20s -> triggers CRITICAL_LOST, followed by 6 valid gameplay frames
        rng = np.random.default_rng(777)
        cutscene = rng.integers(20, 170, size=(540, 960, 3), dtype=np.uint8)
        frames = [(i * 20.0, cutscene) for i in range(9)]
        for k in range(6):
            frames.append((180.0 + k * 0.5, _render_minimap_frame(base_map, 140.0 + k * 3.0, 160.0, mm_cfg)))

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            learner = OpenWorldVideoLearner(
                resource_manager=rm,
                terrain_map=tmap,
                detector=CollectibleDetector(),
                vision_pipeline=vp,
                config=VideoLearningConfig(
                    region_id='star_sea',
                    lost_resync_interval=2,
                ),
            )
            rep = learner.learn_from_frames(frames)

        # Must recover after CRITICAL_LOST cooldown and localize subsequent valid frames (not permanently bricked)
        self.assertGreaterEqual(rep.localized_frames, 4)
        self.assertEqual(vp.recovery_fsm.state, RecoveryState.NORMAL_TRACKING)

    def test_video_learner_multi_region_probing_never_bricks_candidates(self) -> None:
        map_a = _build_textured_map(320, 320, seed=1001)
        map_b = _build_textured_map(320, 320, seed=2002)
        mm_cfg = MinimapConfig(auto_detect_circle=False)

        pipelines = {}
        terrains = {}
        for rid, bmap in (('reg_a', map_a), ('reg_b', map_b)):
            reg = RegionDescriptor(
                region_id=rid,
                name=rid,
                base_map_path='',
                image_size=(320, 320),
                bounds=WorldBounds(0.0, 0.0, 320.0, 320.0),
                transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
            )
            terrains[rid] = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)
            pipelines[rid] = VisionPipeline(
                region_map=bmap,
                transform=MapCoordinateTransform(region_id=rid, origin_px=(0.0, 0.0)),
                minimap_config=mm_cfg,
            )

        # 10 non-matching frames (dt=20s) would brick both regions into CRITICAL_LOST without probe isolation
        rng = np.random.default_rng(888)
        menu = rng.integers(25, 175, size=(540, 960, 3), dtype=np.uint8)
        frames = [(i * 20.0, menu) for i in range(10)]
        for k in range(4):
            frames.append((200.0 + k * 0.5, _render_minimap_frame(map_b, 150.0 + k * 3.0, 150.0, mm_cfg)))

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            learner = OpenWorldVideoLearner(
                resource_manager=rm,
                terrain_map=terrains['reg_a'],
                detector=CollectibleDetector(),
                region_pipelines=pipelines,
                region_terrains=terrains,
                config=VideoLearningConfig(
                    region_id='reg_a',
                    lost_resync_interval=1,
                    coarse_resync_enabled=False,
                ),
            )
            rep = learner.learn_from_frames(frames)

        self.assertIn('reg_b', rep.regions_detected)
        self.assertGreaterEqual(rep.localized_frames, 3)
        self.assertNotEqual(pipelines['reg_a'].recovery_fsm.state, RecoveryState.CRITICAL_LOST)
        self.assertEqual(pipelines['reg_b'].recovery_fsm.state, RecoveryState.NORMAL_TRACKING)


class TestP07CollectibleDetectorFilteringAndVScore(unittest.TestCase):
    """P0-7: CollectibleDetector target_materials filtering and v_score normalization."""

    def test_v_score_normalization_lifts_starlight_pursuit_above_060_and_065(self) -> None:
        detector = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        base = np.full((540, 960, 3), (75, 95, 80), dtype=np.uint8)

        # 1. Medium orb with v_peak=250 on starlight_pursuit (min_v_peak=242):
        #    BGR (215, 236, 250) -> HSV approx H=17, S=36, V=250
        frame_250 = base.copy()
        cv2.circle(frame_250, (480, 310), 10, (215, 236, 250), -1)
        det_250 = detector.detect(frame_250, target_materials={'starlight_pursuit'})
        self.assertTrue(det_250.detected)
        self.assertEqual(det_250.material_type, 'starlight_pursuit')
        self.assertGreater(det_250.confidence, 0.70, f'Expected v_peak=250 conf > 0.70, got {det_250.confidence}')

        # 2. Small genuine orb (r=7, area ~154, v_peak=255) previously capped at 0.5112 (< 0.65)
        frame_small = base.copy()
        cv2.circle(frame_small, (480, 310), 7, (220, 242, 255), -1)
        det_small = detector.detect(frame_small, target_materials={'starlight_pursuit'})
        self.assertTrue(det_small.detected)
        self.assertEqual(det_small.material_type, 'starlight_pursuit')
        self.assertGreater(det_small.confidence, 0.75, f'Expected small V=255 orb conf > 0.75, got {det_small.confidence}')

    def test_target_materials_prevents_blossoms_shadowing_and_spurious_contact_pickup(self) -> None:
        detector = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        empty = np.full((540, 960, 3), (75, 95, 80), dtype=np.uint8)

        # Frame with ONLY yellow blossoms patch (BGR (40, 240, 250) -> HSV H~28, S~214, V=250)
        blossoms_only = empty.copy()
        cv2.circle(blossoms_only, (280, 220), 14, (40, 240, 250), -1)

        # Frame with BOTH genuine starlight_pursuit orb at (480, 310) AND bright yellow blossoms at (280, 220)
        orb_and_blossoms = blossoms_only.copy()
        cv2.circle(orb_and_blossoms, (480, 310), 7, (220, 242, 255), -1)

        orb_only = empty.copy()
        cv2.circle(orb_only, (480, 310), 7, (220, 242, 255), -1)

        # Backward compatibility: default detect() checks all profiles including blossoms
        det_unfiltered = detector.detect(blossoms_only)
        self.assertTrue(det_unfiltered.detected)
        self.assertEqual(det_unfiltered.material_type, 'blossoms')

        # Filtered detect() with target_materials={'starlight_pursuit'} ignores blossoms completely
        det_blossom_filtered = detector.detect(blossoms_only, target_materials={'starlight_pursuit'})
        self.assertFalse(det_blossom_filtered.detected)

        det_both_filtered = detector.detect(orb_and_blossoms, target_materials={'starlight_pursuit'})
        self.assertTrue(det_both_filtered.detected)
        self.assertEqual(det_both_filtered.material_type, 'starlight_pursuit')
        assert det_both_filtered.center_norm is not None
        self.assertAlmostEqual(det_both_filtered.center_norm[0], 480.0, delta=4.0)
        self.assertAlmostEqual(det_both_filtered.center_norm[1], 310.0, delta=4.0)

        # End-to-end OpenWorldVideoLearner: blossoms appearing mid-approach must NOT trigger a premature pickup
        reg = RegionDescriptor(
            region_id='wishfield',
            name='wishfield',
            base_map_path='',
            image_size=(320, 320),
            bounds=WorldBounds(0.0, 0.0, 320.0, 320.0),
            transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
        )
        tmap = TerrainMap.create_passable_default(reg, cell_size_world=10.0, default_terrain=TerrainType.FLAT_GRASS)

        def _pose_fn(_frame: np.ndarray, ts: float):
            pose = PoseEstimate(
                coord=WorldCoord('wishfield', 100.0 + ts * 20.0, 160.0),
                heading_deg=0.0,
                confidence_level=ConfidenceLevel.HIGH,
                score=0.95,
                source='sim',
                timestamp_monotonic=ts,
            )
            dec = LocalizationRecoveryFSM().step(pose, timestamp_monotonic=ts)
            return pose, dec

        # Sequence: blossoms_only -> orb_only -> orb_and_blossoms (must NOT break streak!) -> orb_only -> empty (1 pickup)
        frames = [
            (0.0, blossoms_only),
            (0.5, orb_only),
            (1.0, orb_and_blossoms),
            (1.5, orb_only),
            (2.0, empty),
            (2.5, blossoms_only),
        ]
        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            learner = OpenWorldVideoLearner(
                resource_manager=rm,
                terrain_map=tmap,
                detector=detector,
                pose_provider=_pose_fn,
                config=VideoLearningConfig(
                    region_id='wishfield',
                    target_materials=('starlight_pursuit',),
                    merge_radius=2.0,
                ),
            )
            rep = learner.learn_from_frames(frames)
            self.assertEqual(
                rep.contact_pickups_confirmed,
                1,
                f'Blossoms frame should not split orb approach into 2 pickups; got {rep.contact_pickups_confirmed}',
            )
            nodes = rm.query_nodes(region_id='wishfield')
            self.assertTrue(all(n.material_type == 'starlight_pursuit' for n in nodes))


if __name__ == '__main__':
    unittest.main(verbosity=2)
