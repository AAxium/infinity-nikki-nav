"""P6-09 单元测试：实机多尺度底图参数对齐、触碰采集模式闭环与 --probe-live 零输入探针。"""
from __future__ import annotations

import ast
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, List, Tuple
import unittest

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.app import AppRuntimeConfig, AutonomousCollectorApp  # noqa: E402
from core.contracts import ResourceNode, ResourceStatus, WorldCoord  # noqa: E402
from core.input_ctrl import (  # noqa: E402
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    SafeInputExecutor,
    Win32KeyboardDriver,
    Win32MouseDriver,
)
from core.resource import ResourceManager  # noqa: E402
from core.safety import SafetyGuard, VK_F12  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.task import CollectionInteractor, CollectionOutcomeStatus, CollectorConfig  # noqa: E402
from core.task.collector import load_interaction_modes_from_json  # noqa: E402
from core.vision import CollectibleDetector  # noqa: E402

FORBIDDEN_ROOTS = {'ok', 'pynput', 'PySide6', 'shiboken6'}


def _make_textured_map(w: int, h: int, seed: int) -> np.ndarray:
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


def _embed_zoomed_minimap(region_map_bgr: np.ndarray, map_cx: int, map_cy: int, scale_factor: float = 0.20) -> np.ndarray:
    frame = np.full((540, 960, 3), (85, 110, 95), dtype=np.uint8)
    mm_cx, mm_cy, mm_r = 90, 82, 51
    half_map = max(8, int(round(mm_r * scale_factor)))
    crop = region_map_bgr[map_cy - half_map:map_cy + half_map, map_cx - half_map:map_cx + half_map]
    zoomed = cv2.resize(crop, (mm_r * 2, mm_r * 2), interpolation=cv2.INTER_LINEAR)
    yy, xx = np.ogrid[:mm_r * 2, :mm_r * 2]
    circle_mask = (xx - mm_r) ** 2 + (yy - mm_r) ** 2 <= (mm_r - 2) ** 2
    roi = frame[mm_cy - mm_r:mm_cy + mm_r, mm_cx - mm_r:mm_cx + mm_r]
    roi[circle_mask] = zoomed[circle_mask]
    cv2.circle(frame, (mm_cx, mm_cy), mm_r, (235, 235, 235), 2)
    return frame


class _KeySpy:
    def __init__(self) -> None:
        self.key_events: List[Tuple[int, bool]] = []

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.key_events.append((int(inp.ki.wScan), bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)))
        return int(n_inputs)


class P609PurityAstTest(unittest.TestCase):
    """AST 零禁用依赖门禁。"""

    def test_zero_forbidden_imports(self) -> None:
        targets = list(sorted((REPO_ROOT / 'core').rglob('*.py')))
        targets.append(REPO_ROOT / 'start_nav.py')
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


class AppPanoramicMultiscaleAlignmentTest(unittest.TestCase):
    """AutonomousCollectorApp 对 1024px 全景底图自动对齐多尺度参数并支持零输入定位探针。"""

    def test_app_panoramic_map_probe_locks_low_scale_with_zero_inputs(self) -> None:
        map_img = _make_textured_map(1024, 1024, seed=707)
        frame = _embed_zoomed_minimap(map_img, map_cx=512, map_cy=512, scale_factor=0.20)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            rdir = tmp / 'maps' / 'stoneville'
            rdir.mkdir(parents=True, exist_ok=True)
            cv2.imencode('.png', map_img)[1].tofile(str(rdir / '_map-frame.png'))
            manifest = {
                'region_id': 'stoneville',
                'width': 1024,
                'height': 1024,
                'world_width': 1024,
                'world_height': 1024,
                'origin': [512.0, 512.0],
                'file': '_map-frame.png',
            }
            (rdir / '_manifest.json').write_text(json.dumps(manifest), encoding='utf-8')

            cfg = AppRuntimeConfig(
                db_path=Path(':memory:'),
                map_dir=rdir,
                maps_root=tmp / 'maps',
                learned_world_json=None,
                region_id='stoneville',
                telemetry_path=None,
                control_inbox_path=None,
                dry_run=True,
            )
            with AutonomousCollectorApp(cfg) as app:
                vp = app._build_vision_pipeline_for_region('stoneville')
                self.assertTrue(vp.preprocessor.config.auto_detect_circle)
                self.assertTrue(vp.locator.config.multiscale_enabled)
                self.assertEqual(vp.locator.config.min_multiscale_tpl_px, 14)

                probe = app.probe_live_localization(frame_bgr=frame, region_id='stoneville')
                self.assertEqual(probe['schema_version'], 'live_probe_v1')
                self.assertEqual(probe['status'], 'ok')
                self.assertEqual(probe['inputs_sent'], 0)
                self.assertTrue(probe['is_pose_trusted'])
                self.assertAlmostEqual(probe['locked_scale'], 0.20, delta=0.06)


class ContactPickupModeTest(unittest.TestCase):
    """触碰型采集物（starlight_pursuit）无 F 提示自动确认采集成功并回写冷却，普通材料仍按 F 交互。"""

    def test_contact_mode_confirms_without_f_key_and_key_mode_still_presses_f(self) -> None:
        modes = load_interaction_modes_from_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        self.assertEqual(modes.get('starlight_pursuit'), 'contact')

        detector = CollectibleDetector.from_profiles_json(REPO_ROOT / 'configs' / 'collectible_profiles.json')
        spy = _KeySpy()
        guard = SafetyGuard(emergency_vks=(VK_F12,), key_state_fn=lambda _: 0, watch_signal_file=False)
        kb = Win32KeyboardDriver(send_input_fn=spy, register_atexit=False, sleep_fn=lambda _: None)
        ms = Win32MouseDriver(send_input_fn=spy, sleep_fn=lambda _: None)
        exe = SafeInputExecutor(safety_guard=guard, keyboard=kb, mouse=ms)

        # 构造含暖金白星光光球的大世界帧（无 F 提示框）与吸收后空白帧
        orb_frame = np.full((540, 960, 3), (75, 100, 80), dtype=np.uint8)
        cv2.circle(orb_frame, (480, 300), 14, (220, 240, 255), -1)
        empty_frame = np.full((540, 960, 3), (75, 100, 80), dtype=np.uint8)

        stardust_frame = np.full((540, 960, 3), (75, 100, 80), dtype=np.uint8)
        cv2.circle(stardust_frame, (480, 310), 14, (240, 75, 245), -1)
        cv2.rectangle(stardust_frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(stardust_frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(stardust_frame, (622, 287), (678, 298), (242, 242, 242), -1)

        with NavDatabase(':memory:') as db:
            rm = ResourceManager(db)
            n_contact = ResourceNode(
                node_id='stoneville:starlight_pursuit:c1',
                material_type='starlight_pursuit',
                coord=WorldCoord(region_id='stoneville', x=10.0, y=10.0),
            )
            n_key = ResourceNode(
                node_id='stoneville:stardust:k1',
                material_type='stardust',
                coord=WorldCoord(region_id='stoneville', x=20.0, y=10.0),
            )
            rm.upsert_node(n_contact, now_ts=1.0)
            rm.upsert_node(n_key, now_ts=1.0)

            collector = CollectionInteractor(
                detector=detector,
                executor=exe,
                resource_manager=rm,
                db=db,
                config=CollectorConfig(contact_materials=('starlight_pursuit',)),
            )

            # 1. starlight_pursuit（触碰模式）：第 1 帧见光球靠近，第 2 帧光球消失 -> 直接 SUCCESS 且 0 次 F 键按下
            r1 = collector.step(n_contact.node_id, 'starlight_pursuit', orb_frame, now_ts=10.0)
            self.assertEqual(r1.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
            r2 = collector.step(n_contact.node_id, 'starlight_pursuit', empty_frame, now_ts=10.5)
            self.assertEqual(r2.status, CollectionOutcomeStatus.SUCCESS)
            self.assertEqual(len(spy.key_events), 0, '触碰型采集不应发送 F 键')
            updated_c = rm.get_node(n_contact.node_id)
            assert updated_c is not None
            self.assertEqual(updated_c.status, ResourceStatus.COLLECTED_COOLDOWN)

            # 2. stardust（普通按键模式）：检测到目标后必须触发 F 键交互
            rk1 = collector.step(n_key.node_id, 'stardust', stardust_frame, now_ts=20.0)
            self.assertEqual(rk1.status, CollectionOutcomeStatus.INTERACTION_RETRYING)
            self.assertGreater(len(spy.key_events), 0, '普通采集物仍应发送 F 键')


class ProbeLiveCliTest(unittest.TestCase):
    """start_nav.py --probe-live 零输入 CLI 冒烟测试。"""

    def test_probe_live_cli_exits_zero_with_valid_json(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / 'start_nav.py'),
                '--probe-live',
                '--dry-run',
                '--region',
                'wishfield',
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f'CLI 异常退出: stderr={proc.stderr}')
        payload = json.loads(proc.stdout)
        self.assertEqual(payload['schema_version'], 'live_probe_v1')
        self.assertEqual(payload['inputs_sent'], 0)
        self.assertIn('locked_scale', payload)
        self.assertIn('confidence_level', payload)

    def test_focus_game_flag_supported_in_dry_run_probe(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / 'start_nav.py'),
                '--probe-live',
                '--focus-game',
                '--dry-run',
                '--region',
                'wishfield',
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f'CLI 异常退出: stderr={proc.stderr}')
        payload = json.loads(proc.stdout)
        self.assertEqual(payload['schema_version'], 'live_probe_v1')
        self.assertEqual(payload['inputs_sent'], 0)


if __name__ == '__main__':
    unittest.main()
