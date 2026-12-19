"""独立动态采集系统运行时装配器（零 OK-script、零 PySide6、零 pynput 依赖）。

负责一键装配 P1–P5 全链路模块：
  - SafetyGuard + Win32 抓帧/窗口定位 + SafeInputExecutor
  - VisionPipeline + CollectibleDetector
  - RegionRegistry + TerrainMap + WaypointGraph + NavDatabase + ResourceManager
  - DynamicPlanner + RealtimeNavigationController + CollectionInteractor + CollectionTaskEngine
并提供：
  - dry_run 离线仿真闭环模式（零物理键鼠发送，零真实窗口依赖）
  - 实机窗口绑定运行模式（未找到窗口时安全保持等待并释放按键，绝不盲发输入）
  - 原子 JSON 遥测快照输出与控制台指令信箱消费（供 console/ Web 监控台跨进程联动）
"""
from __future__ import annotations

from collections import deque
import ctypes
from dataclasses import dataclass
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

import cv2
import numpy as np

from core.reference_frame import check_client
from core.contracts import (
    ConfidenceLevel,
    FramePacket,
    LocalizationDecision,
    PoseEstimate,
    RecoveryState,
    ResourceNode,
    WorldCoord,
)
from core.input_ctrl import (
    CaptureError,
    GameWindowLocator,
    HwndMessageKeyboardDriver,
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_KEYUP,
    SUPPORTED_INPUT_BACKENDS,
    SafeInputExecutor,
    SerialHIDKeyboardDriver,
    SerialHIDMouseDriver,
    SerialHIDTransport,
    Win32BitBltCapture,
    Win32KeyboardDriver,
    Win32MouseDriver,
    WindowNotFoundError,
    XInputGamepadDriver,
    find_viewport_hwnd,
)
from core.mapping import (
    CoordinateTransform,
    RegionDescriptor,
    RegionRegistry,
    TerrainMap,
    TerrainType,
    WaypointGraph,
    WorldBounds,
)
from core.mapping.region import resolve_region_dir
from core.movement import (
    FollowerConfig,
    NavControllerConfig,
    PIDConfig,
    PathFollower,
    RealtimeNavigationController,
    RecoveryConfig,
    UnstuckRecoveryController,
)
from core.movement.pid import (
    bearing_to_target_deg,
    load_pid_damping_params,
    shortest_angular_error_deg,
)
from core.planner import CollectionGoal, DynamicPlanner, ReplanConfig
from core.resource import ResourceManager
from core.safety import SafetyGuard, VK_END, VK_F12
from core.storage import NavDatabase
from core.task import (
    CollectionInteractor,
    CollectionTaskEngine,
    CollectorConfig,
    TaskEngineConfig,
    TaskState,
    TaskTelemetrySnapshot,
)
from core.task.collector import load_interaction_modes_from_json
from core.vision import (
    CollectibleDetector,
    FrameNormalizer,
    LocatorConfig,
    MapCoordinateTransform,
    MinimapConfig,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VideoLearningReport,
    VisionPipeline,
)


@dataclass(frozen=True)
class AppRuntimeConfig:
    """独立运行时装配配置（彻底脱离 routes/ 历史固定路线，基于 maps/ 独立底图与视频学习库）。"""

    db_path: Path = Path('data/nav.db')
    map_dir: Path = Path('maps/wishfield')
    maps_root: Optional[Path] = Path('maps')
    routes_seed_dir: Optional[Path] = None
    profiles_path: Optional[Path] = Path('configs/collectible_profiles.json')
    learned_world_json: Optional[Path] = Path('data/learned_world.json')
    terrain_json_path: Optional[Path] = None
    region_id: str = 'wishfield'
    auto_select_region: bool = False
    allowed_regions: Optional[Tuple[str, ...]] = None
    preferred_materials: Tuple[str, ...] = ()
    window_title_keywords: Tuple[str, ...] = ('无限暖暖', '暖暖')
    telemetry_path: Optional[Path] = Path('cache/nav_runtime_telemetry.json')
    control_inbox_path: Optional[Path] = Path('cache/nav_control_inbox.json')
    dry_run: bool = False
    max_task_duration_sec: float = 1800.0
    max_target_duration_sec: float = 120.0
    max_unfocused_sec: float = 10.0
    cell_size_world: float = 10.0
    enable_hotkey_monitor: bool = False
    assist_mode: bool = False
    adaptive_multiscale_vision: bool = True
    multiscale_factors: Tuple[float, ...] = (0.14, 0.16, 0.20, 0.26, 0.34, 0.48, 0.70, 1.0)
    min_multiscale_tpl_px: int = 14
    input_backend: str = 'scancode'
    serial_port: str = ''
    serial_baudrate: int = 115200
    nav_params_path: Optional[Path] = Path('configs/v34_nav_params.json')
    trace_movement: bool = False
    trace_dir: Path = Path('cache/live_traces')
    trace_max_bytes: int = 8 * 1024 * 1024
    require_pickup_receipt: bool = True


def build_region_vision(active_reg, config: AppRuntimeConfig, *, simulation=False) -> VisionPipeline:
    """共享单区域视觉管线，构造时不连接游戏、不打开采集库或输入设备。"""
    if not active_reg.base_map_path:
        raise ValueError(f'区域 {active_reg.region_id} 无可用底图')
    base = Path(active_reg.base_map_path).parent
    resolve_region_dir(active_reg.region_id, Path(config.maps_root or base.parent), base, simulation=simulation)
    map_img = None
    if active_reg.base_map_path and Path(active_reg.base_map_path).is_file():
        map_img = cv2.imdecode(np.fromfile(active_reg.base_map_path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if map_img is None:
        raise ValueError(f'区域 {active_reg.region_id} 底图读取失败')

    is_panoramic = max(map_img.shape[:2]) <= 1280
    use_adaptive = bool(config.adaptive_multiscale_vision) or is_panoramic
    if use_adaptive:
        mm_cfg = MinimapConfig(center_norm=(90.1, 82.0), radius_px=51, auto_detect_circle=True)
        loc_cfg = LocatorConfig(
            multiscale_enabled=True,
            multiscale_factors=tuple(config.multiscale_factors),
            min_multiscale_tpl_px=int(config.min_multiscale_tpl_px),
        )
    else:
        mm_cfg = MinimapConfig()
        loc_cfg = LocatorConfig()

    return VisionPipeline(
        region_map=map_img,
        transform=MapCoordinateTransform.from_region(active_reg),
        minimap_config=mm_cfg,
        locator_config=loc_cfg,
    )


class _DryRunInputBus:
    """dry-run 虚拟 SendInput 总线：记录虚拟键鼠事件，绝不触碰真实系统输入。"""

    def __init__(self) -> None:
        self.key_events: List[Tuple[int, bool]] = []
        self.step_mouse_dx: int = 0

    def __call__(self, n_inputs: int, p_inputs: Any, cb_size: int) -> int:
        inp = ctypes.cast(p_inputs, ctypes.POINTER(INPUT)).contents
        if inp.type == INPUT_KEYBOARD:
            self.key_events.append((int(inp.ki.wScan), bool(inp.ki.dwFlags & KEYEVENTF_KEYUP)))
        elif inp.type == INPUT_MOUSE:
            self.step_mouse_dx += int(inp.mi.dx)
        return int(n_inputs)

    def consume_mouse_dx(self) -> int:
        val = self.step_mouse_dx
        self.step_mouse_dx = 0
        return val


def _wrap_deg(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


class _DryRunKinematicSim:
    """dry-run 二维运动学仿真器（+x 东，+y 南，heading 东=0° 北=+90° 逆时针为正）。"""

    def __init__(
        self,
        region_id: str,
        x: float,
        y: float,
        keyboard: Win32KeyboardDriver,
        bus: _DryRunInputBus,
        pixels_per_deg: float = 6.0,
        walk_speed: float = 12.0,
        sprint_speed: float = 20.0,
    ) -> None:
        self.region_id = region_id
        self.x = float(x)
        self.y = float(y)
        self.heading_deg: float = 0.0
        self._keyboard = keyboard
        self._bus = bus
        self._pixels_per_deg = pixels_per_deg
        self._walk_speed = walk_speed
        self._sprint_speed = sprint_speed

    def advance(self, dt_sec: float) -> None:
        # 匹配实机 UE5 鼠标右正物理约定：dx > 0 视角顺时针右转（heading_deg 减小），dx < 0 逆时针左转（heading_deg 增大）
        dx = self._bus.consume_mouse_dx()
        if dx != 0:
            self.heading_deg = _wrap_deg(self.heading_deg - dx / self._pixels_per_deg)
        pressed = self._keyboard.tracker.pressed_keys
        speed = self._sprint_speed if 'SHIFT' in pressed else self._walk_speed
        rad = math.radians(self.heading_deg)
        fwd_x, fwd_y = math.cos(rad), -math.sin(rad)
        right_x, right_y = math.sin(rad), math.cos(rad)
        vx, vy = 0.0, 0.0
        if 'W' in pressed:
            vx += fwd_x * speed
            vy += fwd_y * speed
        if 'S' in pressed:
            vx -= fwd_x * speed * 0.7
            vy -= fwd_y * speed * 0.7
        if 'D' in pressed:
            vx += right_x * speed * 0.7
            vy += right_y * speed * 0.7
        if 'A' in pressed:
            vx -= right_x * speed * 0.7
            vy -= right_y * speed * 0.7
        self.x += vx * dt_sec
        self.y += vy * dt_sec

    def pose_and_decision(self, now_ts: float) -> Tuple[PoseEstimate, LocalizationDecision]:
        pose = PoseEstimate(
            coord=WorldCoord(region_id=self.region_id, x=self.x, y=self.y),
            heading_deg=self.heading_deg,
            confidence_level=ConfidenceLevel.HIGH,
            score=0.95,
            source='dry_run_sim',
            timestamp_monotonic=now_ts,
        )
        decision = LocalizationDecision(
            confidence_level=ConfidenceLevel.HIGH,
            confidence_score=0.95,
            recovery_state=RecoveryState.NORMAL_TRACKING,
            should_halt_movement=False,
            is_pose_trusted=True,
            recommended_action='CONTINUE',
            reason='dry_run_locked',
        )
        return pose, decision


def _make_dry_run_frame(material_type: Optional[str] = None, with_prompt: bool = False) -> np.ndarray:
    frame = np.full((540, 960, 3), (95, 125, 100), dtype=np.uint8)
    if material_type == 'starlight_pursuit':
        cv2.circle(frame, (480, 300), 14, (220, 240, 255), -1)
    elif material_type == 'stardust':
        cv2.circle(frame, (480, 310), 14, (240, 75, 245), -1)
    elif material_type == 'starlight_crystal':
        cv2.circle(frame, (480, 310), 14, (245, 220, 60), -1)
    elif material_type == 'blossoms':
        cv2.circle(frame, (480, 310), 14, (40, 215, 245), -1)
    if with_prompt:
        cv2.rectangle(frame, (580, 275), (695, 310), (30, 30, 35), -1)
        cv2.rectangle(frame, (590, 282), (612, 303), (248, 248, 248), -1)
        cv2.rectangle(frame, (622, 287), (678, 298), (242, 242, 242), -1)
    return frame


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + f'.{os.getpid()}.tmp')
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp_path, path)


def snapshot_to_dict(
    snap: TaskTelemetrySnapshot,
    *,
    dry_run: bool,
    is_stopped: bool,
    stop_reason: Optional[str],
    window_found: bool,
    seed_stats: Dict[str, Any],
) -> Dict[str, Any]:
    """将 TaskTelemetrySnapshot 序列化为跨进程 JSON 遥测字典。"""
    pose_dict: Optional[Dict[str, Any]] = None
    if snap.pose is not None and snap.pose.coord is not None:
        pose_dict = {
            'region_id': snap.pose.coord.region_id,
            'x': round(float(snap.pose.coord.x), 3),
            'y': round(float(snap.pose.coord.y), 3),
            'heading_deg': round(float(snap.pose.heading_deg), 2) if snap.pose.heading_deg is not None else None,
            'score': round(float(snap.pose.score), 4),
            'source': snap.pose.source,
        }
    return {
        'schema_version': 'nav_runtime_v1',
        'updated_at': datetime.now().isoformat(timespec='seconds'),
        'updated_ts': time.time(),
        'dry_run': bool(dry_run),
        'window_found': bool(window_found),
        'state': snap.state.value,
        'collected_counts': dict(snap.collected_counts),
        'target_counts': dict(snap.target_counts),
        'active_target_id': snap.active_target_id,
        'pose': pose_dict,
        'confidence_level': snap.confidence_level.value,
        'replan_count': int(snap.replan_count),
        'map_open_count': int(snap.map_open_count),
        'recovery_count': int(snap.recovery_count),
        'collections_succeeded': int(snap.collections_succeeded),
        'collections_depleted': int(snap.collections_depleted),
        'collections_timeout': int(snap.collections_timeout),
        'discovered_nodes_count': int(snap.discovered_nodes_count),
        'elapsed_sec': round(float(snap.elapsed_sec), 3),
        'exit_reason': snap.exit_reason,
        'assist_mode': bool(snap.assist_mode),
        'turn_deg': snap.turn_deg,
        'turn_hint': snap.turn_hint,
        'target_distance': snap.target_distance,
        'safety': {
            'is_stopped': bool(is_stopped),
            'stop_reason': stop_reason,
        },
        'seed_stats': dict(seed_stats),
    }


class AutonomousCollectorApp:
    """独立动态采集系统主控装配器（支持 dry-run 与实机窗口绑定运行）。"""

    def __init__(self, config: Optional[AppRuntimeConfig] = None) -> None:
        self._config: AppRuntimeConfig = config or AppRuntimeConfig()
        self._initialized: bool = False
        self._closed: bool = False

        self._safety_guard: Optional[SafetyGuard] = None
        self._keyboard: Any = None
        self._mouse: Any = None
        self._executor: Optional[SafeInputExecutor] = None
        self._active_input_backend: str = str(self._config.input_backend or 'scancode')
        self._serial_transport: Optional[SerialHIDTransport] = None
        self._window_locator: Optional[GameWindowLocator] = None
        self._capturer: Optional[Win32BitBltCapture] = None

        self._db: Optional[NavDatabase] = None
        self._resource_manager: Optional[ResourceManager] = None
        self._region_registry: Optional[RegionRegistry] = None
        self._terrain_maps: Dict[str, TerrainMap] = {}
        self._waypoint_graphs: Dict[str, WaypointGraph] = {}
        self._planner: Optional[DynamicPlanner] = None
        self._nav_controller: Optional[RealtimeNavigationController] = None
        self._detector: Optional[CollectibleDetector] = None
        self._collector: Optional[CollectionInteractor] = None
        self._vision_pipeline: Optional[VisionPipeline] = None
        self._engine: Optional[CollectionTaskEngine] = None

        self._dry_run_bus: Optional[_DryRunInputBus] = None
        self._dry_run_sim: Optional[_DryRunKinematicSim] = None
        self._active_region_id: str = str(self._config.region_id or 'wishfield')
        self._seed_stats: Dict[str, Any] = {}
        self._processed_cmd_ids: Set[str] = set()
        self._last_snapshot: Optional[TaskTelemetrySnapshot] = None
        self._window_found: bool = False
        self._sim_clock: float = 0.0
        self._wall_time_fn = time.time
        self._mono_time_fn = time.monotonic
        self._last_live_tick_mono: Optional[float] = None
        self._trace_file_path: Optional[Path] = None
        self._trace_fp: Optional[Any] = None
        self._trace_bytes_written: int = 0
        self._trace_started_at: Optional[float] = None
        self._trace_truncated = False
        self._pose_history_2s: Deque[Tuple[float, str, float, float]] = deque()
        self._pixels_per_deg: float = 6.0

    def __enter__(self) -> 'AutonomousCollectorApp':
        try:
            self.initialize()
        except Exception:
            self.close()
            raise
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    @property
    def config(self) -> AppRuntimeConfig:
        return self._config

    @property
    def engine(self) -> CollectionTaskEngine:
        if self._engine is None:
            raise RuntimeError('AutonomousCollectorApp 尚未初始化，请先调用 initialize()')
        return self._engine

    @property
    def safety_guard(self) -> SafetyGuard:
        if self._safety_guard is None:
            raise RuntimeError('AutonomousCollectorApp 尚未初始化，请先调用 initialize()')
        return self._safety_guard

    @property
    def safe_input(self) -> SafeInputExecutor:
        if self._executor is None:
            raise RuntimeError('AutonomousCollectorApp 尚未初始化，请先调用 initialize()')
        return self._executor

    @property
    def resource_manager(self) -> ResourceManager:
        if self._resource_manager is None:
            raise RuntimeError('AutonomousCollectorApp 尚未初始化，请先调用 initialize()')
        return self._resource_manager

    @property
    def seed_stats(self) -> Dict[str, Any]:
        return dict(self._seed_stats)

    @property
    def active_region_id(self) -> str:
        return self._active_region_id

    @property
    def active_input_backend(self) -> str:
        return self._active_input_backend

    def _create_live_input_drivers(
        self,
        *,
        pixels_per_deg: Optional[float] = None,
        max_step_pixels: Optional[int] = None,
    ) -> Tuple[Any, Any, str]:
        """根据配置构造实机输入后端驱动（支持 scancode / dev_compat / hwnd_msg / xinput / serial_hid）。"""
        backend = str(self._config.input_backend or 'scancode').strip().lower()
        if backend not in SUPPORTED_INPUT_BACKENDS:
            raise ValueError(
                f'不支持的 input_backend={backend!r}，可选值：{SUPPORTED_INPUT_BACKENDS}'
            )
        ppd = float(self._pixels_per_deg if pixels_per_deg is None else pixels_per_deg)
        max_step = int(max_step_pixels) if (max_step_pixels is not None and int(max_step_pixels) > 0) else 180
        if backend == 'dev_compat':
            return (
                Win32KeyboardDriver(register_atexit=True, mode='dev_compat'),
                Win32MouseDriver(pixels_per_deg=ppd, max_step_pixels=max_step),
                'dev_compat',
            )
        if backend == 'hwnd_msg':
            return (
                HwndMessageKeyboardDriver(hwnd=0, register_atexit=True),
                Win32MouseDriver(pixels_per_deg=ppd, max_step_pixels=max_step),
                'hwnd_msg',
            )
        if backend == 'xinput':
            pad = XInputGamepadDriver(register_atexit=True)
            if pad.is_available:
                return pad, pad, 'xinput'
            # 环境未安装 vgamepad / ViGEmBus 时优雅降级为 dev_compat，不崩溃
            return (
                Win32KeyboardDriver(register_atexit=True, mode='dev_compat'),
                Win32MouseDriver(pixels_per_deg=ppd, max_step_pixels=max_step),
                'dev_compat(fallback_from_xinput)',
            )
        if backend == 'serial_hid':
            port = str(self._config.serial_port or 'COM3').strip()
            transport = SerialHIDTransport(port=port, baudrate=int(self._config.serial_baudrate))
            self._serial_transport = transport
            return (
                SerialHIDKeyboardDriver(transport=transport, register_atexit=True),
                SerialHIDMouseDriver(transport=transport, pixels_per_deg=ppd, max_step_pixels=max_step),
                f'serial_hid({port})',
            )
        return (
            Win32KeyboardDriver(register_atexit=True, mode='scancode'),
            Win32MouseDriver(pixels_per_deg=ppd, max_step_pixels=max_step),
            'scancode',
        )

    @property
    def region_registry(self) -> RegionRegistry:
        if self._region_registry is None:
            raise RuntimeError('AutonomousCollectorApp 尚未初始化，请先调用 initialize()')
        return self._region_registry

    def _register_dir_region(
        self,
        registry: RegionRegistry,
        waypoint_graphs: Dict[str, WaypointGraph],
        rid: str,
        rdir: Path,
        *,
        set_active: bool = False,
    ) -> bool:
        manifest_path = rdir / '_manifest.json'
        if not manifest_path.is_file():
            return False
        stations_path = rdir / '_stations.json'
        region = RegionRegistry.from_region_manifest(manifest_path, region_id=rid)
        registry.register_region(region, set_active=set_active)
        if stations_path.is_file():
            waypoint_graphs[rid] = WaypointGraph.from_legacy_stations(stations_path, region=region)
        else:
            waypoint_graphs[rid] = WaypointGraph()
        return True

    def _is_valid_live_region(self, reg: RegionDescriptor) -> bool:
        if not reg.base_map_path:
            return False
        base_dir = Path(reg.base_map_path).parent
        maps_root = Path(self._config.maps_root) if self._config.maps_root is not None else base_dir.parent
        try:
            resolve_region_dir(reg.region_id, maps_root, base_dir, simulation=False)
            return True
        except (ValueError, OSError):
            return False

    def _pick_best_region(
        self,
        rm: ResourceManager,
        registry: RegionRegistry,
        preferred_materials: Optional[Tuple[str, ...]] = None,
    ) -> str:
        all_nodes = rm.query_nodes(region_id=None)
        regions = registry.list_regions()
        registered_ids = {r.region_id for r in regions}
        eligible_ids = registered_ids
        if not self._config.dry_run:
            # 实机自动选区时剔除重复占位底图（如沿用星海样图的 wishfield），仅在真实可用区域中择优
            valid_live_ids = {r.region_id for r in regions if self._is_valid_live_region(r)}
            if valid_live_ids:
                eligible_ids = valid_live_ids
        if self._config.allowed_regions:
            allowed_set = {str(r).strip() for r in self._config.allowed_regions if str(r).strip()}
            filtered = eligible_ids & allowed_set
            if filtered:
                eligible_ids = filtered
        mats = {m for m in (preferred_materials or ()) if m}
        counts: Dict[str, int] = {}
        for n in all_nodes:
            if n.region_id not in eligible_ids:
                continue
            if mats and n.material_type not in mats:
                continue
            counts[n.region_id] = counts.get(n.region_id, 0) + 1
        if not counts and mats:
            for n in all_nodes:
                if n.region_id in eligible_ids:
                    counts[n.region_id] = counts.get(n.region_id, 0) + 1
        if counts:
            # 按节点数降序、区域名升序确定性选择
            return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        if self._config.region_id and self._config.region_id in eligible_ids:
            return self._config.region_id
        return sorted(eligible_ids)[0]

    def _load_region_and_seeds(self, rm: ResourceManager) -> Tuple[RegionRegistry, Dict[str, TerrainMap], Dict[str, WaypointGraph]]:
        map_dir = Path(self._config.map_dir)
        registry = RegionRegistry()
        waypoint_graphs: Dict[str, WaypointGraph] = {}
        default_rid = str(self._config.region_id or 'wishfield')

        # 1. 优先注册显式指定的 map_dir / default_rid（确保 --map-dir 指向自定义目录时不被 maps_root 覆盖）
        if not self._register_dir_region(registry, waypoint_graphs, default_rid, map_dir, set_active=True):
            region = RegionDescriptor(
                region_id=default_rid,
                name=default_rid,
                base_map_path='',
                image_size=(200, 200),
                bounds=WorldBounds(0.0, 0.0, 200.0, 200.0),
                transform=CoordinateTransform.from_linear(1.0, 1.0, 0.0, 0.0),
            )
            registry.register_region(region, set_active=True)
            waypoint_graphs[default_rid] = WaypointGraph()

        # 2. 自动扫描 maps_root 下全部包含 _map-frame.png 与 _manifest.json 的其余有效区域
        registered_ids = {r.region_id for r in registry.list_regions()}
        if self._config.maps_root is not None:
            mroot = Path(self._config.maps_root)
            if mroot.is_dir():
                for child in sorted(mroot.iterdir(), key=lambda p: p.name):
                    if not child.is_dir() or child.name == 'raw' or child.name in registered_ids:
                        continue
                    if (child / '_map-frame.png').is_file() and (child / '_manifest.json').is_file():
                        self._register_dir_region(
                            registry,
                            waypoint_graphs,
                            child.name,
                            child,
                            set_active=False,
                        )
                        registered_ids.add(child.name)

        # 若调用方显式传入了临时测试夹具 routes_seed_dir，则兼容提取其去序种子（默认 None，生产环境绝不依赖 routes/）
        if (
            not rm.query_nodes(region_id=default_rid)
            and self._config.routes_seed_dir is not None
            and (Path(self._config.routes_seed_dir) / '_manifest.json').is_file()
        ):
            from tools.migrate_legacy_routes import extract_legacy_seed

            extracted = extract_legacy_seed(self._config.routes_seed_dir, region_id=default_rid)
            now_ts = time.time()
            for node in extracted['resources']:
                rm.upsert_node(node, now_ts=now_ts)
            self._seed_stats = dict(extracted['stats'])
            self._seed_stats['seeded_into_db'] = len(extracted['resources'])
            self._active_region_id = default_rid
            terrain_maps_compat: Dict[str, TerrainMap] = {}
            for reg in extracted['region_registry'].list_regions():
                terrain_maps_compat[reg.region_id] = TerrainMap.create_passable_default(
                    reg,
                    cell_size_world=self._config.cell_size_world,
                    default_terrain=TerrainType.ROAD,
                )
            return extracted['region_registry'], terrain_maps_compat, {default_rid: extracted['waypoint_graph']}

        # 若数据库为空且存在视频学习导出的 learned_world.json，则按各自 region_id 全量导入多区域资源点
        loaded_from_learned = 0
        existing_all_nodes = rm.query_nodes(region_id=None)
        if not existing_all_nodes and self._config.learned_world_json is not None:
            lpath = Path(self._config.learned_world_json)
            if lpath.is_file():
                try:
                    raw = json.loads(lpath.read_text(encoding='utf-8'))
                    items = raw.get('resources') if isinstance(raw, dict) else None
                    if isinstance(items, list):
                        now_ts = time.time()
                        for item in items:
                            if not isinstance(item, dict):
                                continue
                            node_rid = str(item.get('region_id') or default_rid)
                            rm.upsert_node(
                                ResourceNode(
                                    node_id=str(item['node_id']),
                                    material_type=str(item['material_type']),
                                    coord=WorldCoord(
                                        region_id=node_rid,
                                        x=float(item['x']),
                                        y=float(item['y']),
                                    ),
                                    est_qty=int(item.get('est_qty', 1)),
                                    confidence=float(item.get('confidence', 0.85)),
                                    source=str(item.get('source', 'video_open_world')),
                                ),
                                now_ts=now_ts,
                            )
                            loaded_from_learned += 1
                except Exception:
                    pass

        # 3. 决定活动区域：显式 --region 优先，auto_select_region / 空 / 'auto' 自动选择目标材料节点最多的区域
        if self._config.auto_select_region or not self._config.region_id or self._config.region_id == 'auto':
            active_rid = self._pick_best_region(rm, registry, self._config.preferred_materials)
        else:
            active_rid = default_rid
        self._active_region_id = active_rid
        registry.set_active_region(active_rid)

        all_db_nodes = rm.query_nodes(region_id=None)
        total_db_nodes = len(all_db_nodes)
        active_db_nodes = len(rm.query_nodes(region_id=active_rid))
        seeded_region_ids = {n.region_id for n in all_db_nodes}
        self._seed_stats = {
            'regions_count': len(seeded_region_ids) if seeded_region_ids else 1,
            'registered_regions_count': len(registry.list_regions()),
            'registered_regions': sorted(r.region_id for r in registry.list_regions()),
            'active_region_id': active_rid,
            'waypoints_count': len(waypoint_graphs.get(active_rid, WaypointGraph())),
            'loaded_from_learned_json': loaded_from_learned,
            'db_resource_nodes': total_db_nodes,
            'active_region_resource_nodes': active_db_nodes,
        }

        terrain_maps: Dict[str, TerrainMap] = {}
        for reg in registry.list_regions():
            if (
                reg.region_id == active_rid
                and self._config.terrain_json_path is not None
                and Path(self._config.terrain_json_path).is_file()
            ):
                terrain_maps[reg.region_id] = TerrainMap.from_dict(
                    json.loads(Path(self._config.terrain_json_path).read_text(encoding='utf-8'))
                )
            else:
                terrain_maps[reg.region_id] = TerrainMap.create_passable_default(
                    reg,
                    cell_size_world=self._config.cell_size_world,
                    default_terrain=TerrainType.ROAD,
                )
        return registry, terrain_maps, waypoint_graphs

    def initialize(self) -> None:
        """幂等初始化全链路模块。"""
        if self._initialized and not self._closed:
            return
        self._closed = False

        # 1. 先加载导航控制标定参数，再初始化安全急停与键鼠驱动（确保 pixels_per_deg / max_steer_dx 同步透传至实机鼠标驱动）
        nav_params: Optional[Dict[str, Any]] = None
        if self._config.dry_run:
            self._safety_guard = SafetyGuard(
                emergency_vks=(VK_F12, VK_END),
                key_state_fn=lambda _: 0,
                watch_signal_file=False,
            )
            self._dry_run_bus = _DryRunInputBus()
            self._keyboard = Win32KeyboardDriver(
                send_input_fn=self._dry_run_bus,
                register_atexit=False,
                sleep_fn=lambda _: None,
            )
            self._mouse = Win32MouseDriver(
                send_input_fn=self._dry_run_bus,
                pixels_per_deg=6.0,
                sleep_fn=lambda _: None,
            )
        else:
            nav_params = (
                load_pid_damping_params(self._config.nav_params_path)
                if self._config.nav_params_path is not None
                else load_pid_damping_params(Path('configs/v34_nav_params.json'))
            )
            self._pixels_per_deg = float(nav_params['pixels_per_deg'])
            raw_max_dx = float(nav_params['max_steer_dx'])
            max_step_px = max(1, int(round(raw_max_dx))) if raw_max_dx > 0.0 else 180
            self._safety_guard = SafetyGuard(emergency_vks=(VK_F12, VK_END))
            if self._config.assist_mode:
                # 纯只读领航模式：强制注入空操作 SendInput，物理级杜绝任何键鼠注入
                _noop_send = lambda _n, _p, _cb: int(_n)  # noqa: E731
                self._keyboard = Win32KeyboardDriver(
                    send_input_fn=_noop_send,
                    register_atexit=False,
                    sleep_fn=lambda _: None,
                )
                self._mouse = Win32MouseDriver(
                    send_input_fn=_noop_send,
                    pixels_per_deg=self._pixels_per_deg,
                    max_step_pixels=max_step_px,
                    sleep_fn=lambda _: None,
                )
            else:
                self._keyboard, self._mouse, self._active_input_backend = self._create_live_input_drivers(
                    pixels_per_deg=self._pixels_per_deg,
                    max_step_pixels=max_step_px,
                )
            if self._config.enable_hotkey_monitor:
                self._safety_guard.start_monitoring()

        self._executor = SafeInputExecutor(
            safety_guard=self._safety_guard,
            keyboard=self._keyboard,
            mouse=self._mouse,
        )

        # 2. 数据库与地图/资源种子
        db_path = self._config.db_path
        if str(db_path) != ':memory:':
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = NavDatabase(db_path)
        self._resource_manager = ResourceManager(self._db)
        self._region_registry, self._terrain_maps, self._waypoint_graphs = self._load_region_and_seeds(
            self._resource_manager
        )

        # 3. P3 双层规划器 & P4 导航协调器（注入全部已注册区域的多区域 WaypointGraph）
        self._planner = DynamicPlanner(
            region_registry=self._region_registry,
            terrain_maps=self._terrain_maps,
            waypoint_graph=self._waypoint_graphs.get(self._active_region_id),
            waypoint_graphs=self._waypoint_graphs,
            resource_manager=self._resource_manager,
            db=self._db,
            replan_config=ReplanConfig(off_route_threshold_world=12.0, off_route_cooldown_sec=1.0),
        )
        if self._config.dry_run:
            follower = PathFollower(
                config=FollowerConfig(
                    intermediate_arrival_radius=3.5,
                    final_arrival_radius=3.0,
                    off_route_threshold_world=12.0,
                    yaw_output_sign=-1.0,
                ),
                pid_config=PIDConfig(kp=0.8, ki=0.02, kd=0.05, deadband_deg=1.5, max_output_deg=35.0),
            )
            recovery = UnstuckRecoveryController(RecoveryConfig())
        else:
            assert nav_params is not None
            follower = PathFollower(
                config=FollowerConfig(
                    intermediate_arrival_radius=3.5,
                    final_arrival_radius=3.0,
                    off_route_threshold_world=12.0,
                    turn_in_place_threshold_deg=float(nav_params['turn_in_place_threshold_deg']),
                    yaw_output_sign=-1.0,
                ),
                pid_config=PIDConfig(
                    kp=0.8,
                    ki=0.02,
                    kd=0.08,
                    deadband_deg=float(nav_params['heading_deadzone_deg']),
                    max_output_deg=35.0,
                    max_slew_rate_deg_per_step=float(nav_params['max_slew_rate_deg_per_step']),
                    max_steer_dx=float(nav_params['max_steer_dx']),
                    pixels_per_deg=self._pixels_per_deg,
                ),
            )
            recovery = UnstuckRecoveryController(
                RecoveryConfig(
                    stall_window_sec=float(nav_params['stuck_window_sec']),
                    min_progress_world=float(nav_params['stuck_min_displacement_world']),
                    recovery_progress_world=float(nav_params['stuck_min_displacement_world']),
                    staged_3tier_mode=True,
                    tier1_jump_observe_sec=float(nav_params['tier1_jump_observe_sec']),
                    tier2_backoff_sec=float(nav_params['tier2_backoff_sec']),
                    tier2_strafe_sec=float(nav_params['tier2_strafe_sec']),
                    tier3_target_cooldown_sec=float(nav_params['tier3_target_cooldown_sec']),
                )
            )
        if self._config.trace_movement:
            tdir = Path(self._config.trace_dir)
            tdir.mkdir(parents=True, exist_ok=True)
            ts_tag = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
            self._trace_file_path = tdir / f'trace_{ts_tag}.jsonl'
            self._trace_fp = self._trace_file_path.open('x', encoding='utf-8', newline='\n', buffering=1)
            self._trace_bytes_written = 0
        nav_cfg = (
            NavControllerConfig(map_check_cooldown_sec=15.0, max_map_opens_per_task=5)
            if self._config.dry_run
            else NavControllerConfig(
                map_check_cooldown_sec=15.0,
                max_map_opens_per_task=0,
                auto_confirm_teleport=False,
                enable_map_check_tap=False,
                enable_teleport_map_tap=False,
            )
        )
        self._nav_controller = RealtimeNavigationController(
            planner=self._planner,
            follower=follower,
            recovery=recovery,
            executor=self._executor,
            db=self._db,
            config=nav_cfg,
        )

        # 4. P5-01 采集物检测与交互执行器（优先加载 configs/collectible_profiles.json 及其 interaction_mode）
        contact_mats: Tuple[str, ...] = ('starlight_pursuit',)
        if self._config.profiles_path is not None and Path(self._config.profiles_path).is_file():
            self._detector = CollectibleDetector.from_profiles_json(self._config.profiles_path)
            modes = load_interaction_modes_from_json(self._config.profiles_path)
            parsed_contacts = tuple(sorted(m for m, mode in modes.items() if mode == 'contact'))
            if parsed_contacts:
                contact_mats = parsed_contacts
        else:
            self._detector = CollectibleDetector()
        self._collector = CollectionInteractor(
            detector=self._detector,
            executor=self._executor,
            resource_manager=self._resource_manager,
            db=self._db,
            config=CollectorConfig(
                simulated_pickups=self._config.dry_run,
                interact_key='F',
                presence_check_frames=2,
                max_interact_attempts=3,
                interact_cooldown_sec=0.1 if self._config.dry_run else 0.5,
                contact_materials=contact_mats,
            ),
        )

        # 5. 视觉定位管线或 dry-run 运动学仿真源
        pose_provider = None
        if self._config.dry_run:
            nodes = self._resource_manager.query_available_nodes(region_id=self._active_region_id)
            if nodes:
                start_x = float(nodes[0].coord.x) - 12.0
                start_y = float(nodes[0].coord.y)
            else:
                active_reg = self._region_registry.get_region(self._active_region_id)
                start_x = (active_reg.bounds.min_x + active_reg.bounds.max_x) * 0.5
                start_y = (active_reg.bounds.min_y + active_reg.bounds.max_y) * 0.5
            assert self._dry_run_bus is not None
            self._dry_run_sim = _DryRunKinematicSim(
                region_id=self._active_region_id,
                x=start_x,
                y=start_y,
                keyboard=self._keyboard,
                bus=self._dry_run_bus,
            )
            pose_provider = lambda _frame, ts: self._dry_run_sim.pose_and_decision(ts)  # noqa: E731
            self._window_found = True
        else:
            title_pat = None
            if self._config.window_title_keywords:
                escaped = '|'.join(re.escape(k) for k in self._config.window_title_keywords if k)
                if escaped:
                    title_pat = re.compile(escaped)
            self._window_locator = GameWindowLocator(title_pattern=title_pat, ensure_dpi_aware=True)
            self._capturer = Win32BitBltCapture(locator=self._window_locator)
            self._vision_pipeline = self._build_vision_pipeline_for_region(self._active_region_id)

        # 6. P5-02 17 状态动态采集任务引擎
        self._engine = CollectionTaskEngine(
            planner=self._planner,
            nav_controller=self._nav_controller,
            collector=self._collector,
            collectible_detector=self._detector,
            resource_manager=self._resource_manager,
            executor=self._executor,
            vision_pipeline=self._vision_pipeline,
            pose_provider=pose_provider,
            db=self._db,
            config=TaskEngineConfig(
                max_task_duration_sec=self._config.max_task_duration_sec,
                max_target_duration_sec=self._config.max_target_duration_sec,
                max_unfocused_sec=self._config.max_unfocused_sec,
                enable_en_route_discovery=(not self._config.assist_mode),
                discovery_min_confidence=0.65 if self._config.dry_run else 0.82,
                discovery_cooldown_sec=0.0 if self._config.dry_run else 3.0,
                assist_mode=bool(self._config.assist_mode),
            ),
        )
        self._last_live_tick_mono = None
        self._initialized = True
        self._write_telemetry(self._engine._snapshot(self._resolve_clock_ts(None)))

    def _resolve_clock_ts(self, now_ts: Optional[float]) -> float:
        """dry_run 使用逻辑仿真时钟 _sim_clock；实机模式使用 Unix wall-clock（对齐 SQLite 冷却时间戳）。"""
        if now_ts is not None:
            ts = float(now_ts)
            if self._config.dry_run:
                self._sim_clock = ts
            return ts
        if self._config.dry_run:
            return self._sim_clock
        return float(self._wall_time_fn())

    def find_uncalibrated_key_materials(self, target_counts: Dict[str, int]) -> List[str]:
        """检查请求采集中缺少拾取回执（receipt）模板标定的按键交互材料列表。"""
        self.initialize()
        assert self._collector is not None and self._detector is not None
        contact_set = set(self._collector.config.contact_materials)
        receipts = getattr(self._detector, 'receipts', None) or {}
        missing: List[str] = []
        for mat, qty in target_counts.items():
            if int(qty) <= 0:
                continue
            mat_name = str(mat)
            if mat_name in contact_set:
                continue
            if mat_name not in receipts:
                missing.append(mat_name)
        return sorted(missing)

    def _build_vision_pipeline_for_region(self, region_id: str, *, simulation=False) -> VisionPipeline:
        """为指定区域构建与视频学习器参数对齐的 VisionPipeline（全景图/自适应模式自动启用低倍率多尺度）。"""
        assert self._region_registry is not None
        active_reg = self._region_registry.get_region(region_id)
        return build_region_vision(active_reg, self._config, simulation=simulation)

    def probe_live_localization(
        self,
        *,
        frame_bgr: Optional[np.ndarray] = None,
        region_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """零输入实机定位自检：仅抓取 1 帧（或使用注入测试帧）并运行 VisionPipeline，绝不发送任何键鼠。"""
        self.initialize()
        target_rid = str(region_id or self._active_region_id)
        vp = (
            self._vision_pipeline
            if (self._vision_pipeline is not None and target_rid == self._active_region_id)
            else self._build_vision_pipeline_for_region(target_rid, simulation=self._config.dry_run and frame_bgr is None)
        )

        raw_img = frame_bgr
        window_found = True
        is_foreground = True
        if raw_img is None:
            if self._config.dry_run:
                raw_img = _make_dry_run_frame()
            else:
                assert self._window_locator is not None and self._capturer is not None
                try:
                    win = self._window_locator.locate()
                except Exception as exc:
                    return {
                        'schema_version': 'live_probe_v1',
                        'status': 'no_game_window',
                        'region_id': target_rid,
                        'window_found': False,
                        'message': f'未检测到可访问的游戏窗口（若游戏以管理员运行，请用管理员终端执行）: {exc}',
                        'inputs_sent': 0,
                    }
                if win is None or win.is_minimized:
                    return {
                        'schema_version': 'live_probe_v1',
                        'status': 'no_game_window',
                        'region_id': target_rid,
                        'window_found': False,
                        'message': '游戏窗口不存在或已最小化，已安全退出。',
                        'inputs_sent': 0,
                    }
                try:
                    cap_pkt = self._capturer.capture(window_info=win)
                except CaptureError as exc:
                    return {
                        'schema_version': 'live_probe_v1',
                        'status': 'capture_failed',
                        'region_id': target_rid,
                        'window_found': True,
                        'message': f'抓帧失败: {exc}',
                        'inputs_sent': 0,
                    }
                raw_img = cap_pkt.raw_bgr
                is_foreground = bool(cap_pkt.is_foreground)

        h, w = raw_img.shape[:2]
        norm_res = FrameNormalizer().normalize(raw_img)
        pkt = FramePacket(
            frame_id=1,
            timestamp_monotonic=time.monotonic(),
            raw_bgr=raw_img,
            norm_bgr=norm_res.frame_bgr,
            raw_size=(w, h),
            client_rect=(0, 0, w, h),
            is_foreground=is_foreground,
        )
        t0 = time.perf_counter()
        vres = vp.process_frame(pkt)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        patch = getattr(vres, 'minimap_patch', None) or getattr(vres, 'patch', None) or vp.preprocessor.preprocess(norm_res.frame_bgr)
        pose = vres.pose
        saved_frame_path: Optional[str] = None
        if not self._config.dry_run and frame_bgr is None:
            try:
                diag_out = Path('cache/probe_live.png')
                diag_out.parent.mkdir(parents=True, exist_ok=True)
                cv2.imencode('.png', norm_res.frame_bgr)[1].tofile(str(diag_out))
                saved_frame_path = str(diag_out)
            except Exception:
                saved_frame_path = None
        return {
            'schema_version': 'live_probe_v1',
            'status': 'ok',
            'region_id': target_rid,
            'window_found': bool(window_found),
            'is_foreground': bool(is_foreground),
            'window_size': [int(w), int(h)],
            'frame_brightness_mean': round(float(norm_res.frame_bgr.mean()), 2),
            'saved_frame_path': saved_frame_path,
            'minimap': {
                'center_norm': [round(float(patch.center_norm[0]), 2), round(float(patch.center_norm[1]), 2)],
                'radius_px': int(patch.radius_px),
                'is_occluded': bool(patch.is_occluded),
                'ui_occluded_ratio': round(float(patch.ui_occluded_ratio), 4),
                'valid_terrain_px': int(cv2.countNonZero(patch.terrain_mask)),
            },
            'pose': {
                'region_id': pose.coord.region_id if pose.coord is not None else target_rid,
                'x': round(float(pose.coord.x), 3) if pose.coord is not None else None,
                'y': round(float(pose.coord.y), 3) if pose.coord is not None else None,
                'heading_deg': round(float(pose.heading_deg), 2) if pose.heading_deg is not None else None,
                'score': round(float(pose.score), 4),
                'tracking_mode': pose.tracking_mode,
            },
            'locked_scale': round(float(vp.locator.locked_scale), 4),
            'confidence_level': pose.confidence_level.value,
            'is_pose_trusted': bool(vres.decision.is_pose_trusted),
            'elapsed_ms': round(float(elapsed_ms), 2),
            'inputs_sent': 0,
        }

    def focus_game_window(self, settle_sec: float = 0.25) -> bool:
        """通过 Win32 API 自动将《无限暖暖》游戏窗口前置激活（dry-run 恒返回 True，绝不发送键鼠）。"""
        self.initialize()
        if self._config.dry_run:
            return True
        assert self._window_locator is not None
        try:
            win = self._window_locator.locate(require_visible=True, allow_minimized=True)
        except (WindowNotFoundError, Exception):
            return False
        if win is None or not getattr(win, 'hwnd', 0):
            return False
        try:
            u32 = ctypes.windll.user32
            hwnd = int(win.hwnd)
            if win.is_minimized:
                u32.ShowWindow(hwnd, 9)  # SW_RESTORE
            else:
                u32.ShowWindow(hwnd, 5)  # SW_SHOW
            u32.BringWindowToTop(hwnd)
            ok = bool(u32.SetForegroundWindow(hwnd))
            if settle_sec > 0.0:
                time.sleep(float(settle_sec))
            return ok or bool(u32.GetForegroundWindow() == hwnd)
        except Exception:
            return False

    def has_game_window(self) -> bool:
        """检查当前是否存在运行中的游戏窗口（dry-run 恒返回 True）。"""
        self.initialize()
        if self._config.dry_run:
            return True
        assert self._window_locator is not None
        try:
            win = self._window_locator.locate()
            self._window_found = win is not None and not win.is_minimized
            return self._window_found
        except (WindowNotFoundError, Exception):
            self._window_found = False
            return False

    def learning_vision(self) -> VisionPipeline:
        """离线学习也使用当前区域的真实底图与多尺度定位参数。"""
        self.initialize()
        return self._vision_pipeline or self._build_vision_pipeline_for_region(self._active_region_id)

    def learn_from_video(
        self,
        video_path: str | Path,
        *,
        materials: Tuple[str, ...] = ('stardust', 'starlight_crystal'),
        sample_fps: float = 5.0,
        merge_radius: float = 4.0,
        export_json_path: Optional[str | Path] = None,
        terrain_json_path: Optional[str | Path] = None,
    ) -> VideoLearningReport:
        """基于 3D 大世界视觉识别从跑图录像自主学习资源点与可通行走廊并写入当前数据库。"""
        self.initialize()
        assert self._resource_manager is not None
        assert self._detector is not None
        terrain = self._terrain_maps[self._active_region_id]
        vision = self.learning_vision()
        learner = OpenWorldVideoLearner(
            resource_manager=self._resource_manager,
            terrain_map=terrain,
            detector=self._detector,
            vision_pipeline=vision,
            config=VideoLearningConfig(
                region_id=self._active_region_id,
                sample_fps=float(sample_fps),
                target_materials=tuple(materials),
                merge_radius=float(merge_radius),
            ),
        )
        report = learner.learn_from_video(
            video_path,
            export_json_path=export_json_path or self._config.learned_world_json,
            terrain_json_path=terrain_json_path or self._config.terrain_json_path,
        )
        self._seed_stats['db_resource_nodes'] = len(
            self._resource_manager.query_nodes(region_id=self._config.region_id)
        )
        return report

    def _write_telemetry(self, snap: TaskTelemetrySnapshot) -> None:
        self._last_snapshot = snap
        if self._config.telemetry_path is None:
            return
        payload = snapshot_to_dict(
            snap,
            dry_run=self._config.dry_run,
            is_stopped=self._safety_guard.is_stopped if self._safety_guard else False,
            stop_reason=self._safety_guard.stop_reason if self._safety_guard else None,
            window_found=self._window_found,
            seed_stats=self._seed_stats,
        )
        _atomic_write_json(Path(self._config.telemetry_path), payload)

    def start_collection(
        self,
        target_counts: Dict[str, int],
        allowed_regions: Optional[Set[str]] = None,
        now_ts: Optional[float] = None,
        allow_teleport: Optional[bool] = None,
    ) -> TaskTelemetrySnapshot:
        """启动多材料动态采集任务。"""
        if not self._config.dry_run and not self._config.assist_mode and target_counts.get('starlight_pursuit', 0) > 0:
            raise ValueError('星光追寻须通过 F2 的标定路线执行，不能按普通材料计数')
        self.initialize()
        if (
            not self._config.dry_run
            and not self._config.assist_mode
            and self._config.require_pickup_receipt
        ):
            missing_receipts = self.find_uncalibrated_key_materials(target_counts)
            if missing_receipts:
                mats_str = ', '.join(missing_receipts)
                raise ValueError(
                    f'实机按键采集缺少拾取回执模板（receipt）标定: {mats_str}。'
                    '请先在 configs/collectible_profiles.json 中为对应材料配置 receipt 模板，'
                    '或改用 --assist-mode / --dry-run 运行。'
                )
        ts = self._resolve_clock_ts(now_ts)
        if not self._config.dry_run:
            self._last_live_tick_mono = float(self._mono_time_fn())
        if self._safety_guard is not None and self._safety_guard.is_stopped:
            snap = self._engine._abort_safe(
                f'estop:{self._safety_guard.stop_reason or "stopped"}', ts
            )
            self._write_telemetry(snap)
            return snap
        effective_allow_teleport = False if allow_teleport is None else bool(allow_teleport)
        goal = CollectionGoal(
            target_counts={str(k): int(v) for k, v in target_counts.items() if int(v) > 0},
            allowed_regions=set(allowed_regions) if allowed_regions else None,
            allow_teleport=effective_allow_teleport,
        )
        self._engine.start(goal=goal, now_ts=ts)
        snap = self._engine._snapshot(ts)
        self._write_telemetry(snap)
        return snap

    def request_stop(self, reason: str = 'USER_STOP', now_ts: Optional[float] = None) -> TaskTelemetrySnapshot:
        """受控停止当前采集任务并释放全部按键。"""
        self.initialize()
        ts = self._resolve_clock_ts(now_ts)
        self._engine.stop(reason=reason, now_ts=ts)
        if self._executor is not None:
            self._executor.keyboard.release_all()
        snap = self._engine._snapshot(ts)
        self._write_telemetry(snap)
        return snap

    def trigger_emergency_stop(
        self,
        reason: str = 'CONSOLE_ESTOP',
        now_ts: Optional[float] = None,
    ) -> TaskTelemetrySnapshot:
        """立即触发 SafetyGuard 物理级急停、释放全部按键并进入 ABORTED_SAFE。"""
        self.initialize()
        ts = self._resolve_clock_ts(now_ts)
        assert self._safety_guard is not None
        assert self._executor is not None
        self._safety_guard.trigger_estop(reason=reason)
        self._executor.keyboard.release_all()
        if not self._engine.state_machine.is_terminal:
            self._engine.stop(reason=f'estop:{reason}', now_ts=ts)
        snap = self._engine._snapshot(ts)
        self._write_telemetry(snap)
        return snap

    @property
    def trace_file_path(self) -> Optional[Path]:
        return self._trace_file_path

    @property
    def trace_truncated(self) -> bool:
        return self._trace_truncated

    def _record_movement_trace(self, snap: TaskTelemetrySnapshot, ts: float) -> None:
        """按主循环频率写入轻量运动控制遥测 JSONL（限制单文件体积不超上限）。"""
        if self._trace_fp is None or self._trace_truncated:
            return
        # 控制器使用固定步长。实机遥测须包含识别、规划和调度的实际耗时。
        if not self._config.dry_run:
            now = time.monotonic()
            if self._trace_started_at is None:
                self._trace_started_at = now
            ts = now - self._trace_started_at
        pose = snap.pose
        region_id = pose.coord.region_id if (pose is not None and pose.coord is not None) else None
        px = round(float(pose.coord.x), 3) if (pose is not None and pose.coord is not None) else None
        py = round(float(pose.coord.y), 3) if (pose is not None and pose.coord is not None) else None
        hdg = round(float(pose.heading_deg), 2) if (pose is not None and pose.heading_deg is not None) else None

        disp_2s = 0.0
        if region_id is not None and px is not None and py is not None:
            if self._pose_history_2s and (
                self._pose_history_2s[-1][1] != region_id
                or ts - self._pose_history_2s[-1][0] > 2.0
            ):
                self._pose_history_2s.clear()
            self._pose_history_2s.append((float(ts), region_id, float(px), float(py)))
            cutoff = float(ts) - 2.0
            while len(self._pose_history_2s) >= 2 and self._pose_history_2s[1][0] <= cutoff:
                self._pose_history_2s.popleft()
            _, _, ox, oy = self._pose_history_2s[0]
            disp_2s = round(math.hypot(float(px) - ox, float(py) - oy), 3)

        else:
            self._pose_history_2s.clear()

        target_bearing = None
        heading_err = None
        steer_dx = 0.0
        forward_held = False
        recovery_stage = 'NONE'

        nav_res = self._engine.last_nav_result if self._engine is not None else None
        if nav_res is not None:
            if nav_res.follow_result is not None:
                heading_err = round(float(nav_res.follow_result.heading_error_deg), 2)
            if nav_res.command is not None:
                steer_dx = round(float(nav_res.command.yaw_delta_deg) * self._pixels_per_deg, 2)
                forward_held = bool(float(nav_res.command.move_vec[1]) > 0.1)
            if nav_res.recovery_output is not None:
                recovery_stage = str(nav_res.recovery_output.tier.value)

        active_tgt = self._engine._active_target if self._engine is not None else None
        if active_tgt is not None and pose is not None and pose.coord is not None:
            target_bearing = round(
                bearing_to_target_deg(pose.coord.x, pose.coord.y, active_tgt.coord.x, active_tgt.coord.y),
                2,
            )
            if heading_err is None and pose.heading_deg is not None:
                heading_err = round(shortest_angular_error_deg(target_bearing, pose.heading_deg), 2)

        row = {
            'ts': round(float(ts), 3),
            'clock': 'simulation' if self._config.dry_run else 'monotonic',
            'state': snap.state.value,
            'region_id': region_id,
            'x': px,
            'y': py,
            'heading_deg': hdg,
            'target_bearing_deg': target_bearing,
            'heading_err_deg': heading_err,
            'steer_dx': steer_dx,
            'forward_held': forward_held,
            'displacement_2s': disp_2s,
            'recovery_stage': recovery_stage,
            'active_target_id': snap.active_target_id,
            'collections_succeeded': int(snap.collections_succeeded),
        }
        line = json.dumps(row, ensure_ascii=False) + '\n'
        size = len(line.encode('utf-8'))
        if self._trace_bytes_written + size > self._config.trace_max_bytes:
            self._trace_truncated = True
            return
        self._trace_fp.write(line)
        self._trace_bytes_written += size

    def _consume_control_inbox(self, now_ts: float) -> None:
        inbox_path = self._config.control_inbox_path
        if inbox_path is None:
            return
        p = Path(inbox_path)
        if not p.is_file():
            return
        try:
            raw = json.loads(p.read_text(encoding='utf-8'))
        except Exception:
            return

        cmds: List[Dict[str, Any]] = []
        if isinstance(raw, dict):
            if 'commands' in raw and isinstance(raw['commands'], list):
                cmds = [c for c in raw['commands'] if isinstance(c, dict)]
            elif 'action' in raw:
                cmds = [raw]
        elif isinstance(raw, list):
            cmds = [c for c in raw if isinstance(c, dict)]

        consumed_any = False
        for cmd in cmds:
            cmd_id = str(cmd.get('id') or '')
            if cmd_id and cmd_id in self._processed_cmd_ids:
                continue
            action = str(cmd.get('action') or '').strip().lower()
            payload = cmd.get('payload') if isinstance(cmd.get('payload'), dict) else {}
            if action in ('nav_emergency_stop', 'emergency_stop', 'estop'):
                self.trigger_emergency_stop(reason=str(payload.get('reason') or 'CONSOLE_ESTOP'), now_ts=now_ts)
                consumed_any = True
            elif action in ('nav_stop', 'stop'):
                self.request_stop(reason=str(payload.get('reason') or 'CONSOLE_STOP'), now_ts=now_ts)
                consumed_any = True
            elif action in ('nav_start', 'start'):
                tc = payload.get('target_counts') or {}
                if isinstance(tc, dict) and tc:
                    regions = payload.get('allowed_regions')
                    self.start_collection(
                        target_counts=tc,
                        allowed_regions=set(regions) if isinstance(regions, list) else None,
                        now_ts=now_ts,
                    )
                    consumed_any = True
            if cmd_id:
                self._processed_cmd_ids.add(cmd_id)

        if consumed_any:
            try:
                _atomic_write_json(p, {'commands': []})
            except Exception:
                pass

    def tick(
        self,
        frame_bgr: Optional[np.ndarray] = None,
        is_foreground: Optional[bool] = None,
        dt_sec: float = 0.05,
        now_ts: Optional[float] = None,
    ) -> TaskTelemetrySnapshot:
        """执行单步全链路闭环并原子刷新遥测 JSON 快照。"""
        self.initialize()
        if self._config.dry_run:
            effective_dt = max(0.0, float(dt_sec))
            if now_ts is None:
                self._sim_clock += effective_dt
                ts = self._sim_clock
            else:
                ts = float(now_ts)
                self._sim_clock = ts
        else:
            now_mono = float(self._mono_time_fn())
            if self._last_live_tick_mono is None:
                effective_dt = max(0.01, min(0.5, float(dt_sec)))
            else:
                measured_dt = now_mono - self._last_live_tick_mono
                effective_dt = max(0.01, min(0.5, measured_dt))
            self._last_live_tick_mono = now_mono
            ts = float(self._wall_time_fn()) if now_ts is None else float(now_ts)

        # 1. 优先消费控制台下发指令（急停 / 停止 / 启动）
        self._consume_control_inbox(ts)

        # 2. 获取帧与前台焦点状态
        frame = frame_bgr
        fg = is_foreground
        if frame is None:
            if self._config.dry_run:
                st = self._engine.state_machine.current_state
                active = self._engine._active_target
                if st == TaskState.VERIFYING_PRESENCE and active is not None:
                    contact = active.material_type in self._collector.config.contact_materials
                    # 离线演练也要实际经过光球出现、吸收两种画面。
                    visible = not contact or not self._collector.contact_visible
                    frame = _make_dry_run_frame(active.material_type if visible else None, with_prompt=not contact)
                else:
                    frame = _make_dry_run_frame(None, with_prompt=False)
                if fg is None:
                    fg = True
                self._window_found = True
            else:
                assert self._window_locator is not None
                assert self._capturer is not None
                try:
                    win = self._window_locator.locate()
                    if win is None or win.is_minimized:
                        self._window_found = False
                        self._executor.keyboard.release_all()
                        snap = self._engine._snapshot(ts)
                        self._write_telemetry(snap)
                        return snap
                    self._window_found = True
                    if isinstance(self._keyboard, HwndMessageKeyboardDriver):
                        self._keyboard.set_hwnd(find_viewport_hwnd(win.hwnd))
                    effective_fg = bool(win.is_foreground) if fg is None else bool(fg)
                    if not effective_fg:
                        # 游戏窗口不在前台时无需执行 1080p BitBlt 与缩放，直接交由任务引擎累计失焦超时并释放按键
                        frame = np.empty((0, 0, 3), dtype=np.uint8)
                        fg = False
                    else:
                        pkt = self._capturer.capture(window_info=win)
                        try:
                            check_client(pkt.raw_size)
                        except ValueError as exc:
                            return self.trigger_emergency_stop(str(exc), now_ts=ts)
                        frame = pkt.norm_bgr
                        fg = bool(pkt.is_foreground) if fg is None else bool(fg)
                except (WindowNotFoundError, CaptureError):
                    self._window_found = False
                    self._executor.keyboard.release_all()
                    snap = self._engine._snapshot(ts)
                    self._write_telemetry(snap)
                    return snap
        else:
            if fg is None:
                fg = True

        # 3. 驱动 17 状态采集任务引擎单步闭环
        snap = self._engine.step(frame, is_foreground=bool(fg), dt_sec=float(effective_dt), now_ts=ts)
        if self._config.dry_run and self._dry_run_sim is not None:
            self._dry_run_sim.advance(float(effective_dt))
        self._write_telemetry(snap)
        if self._config.trace_movement:
            self._record_movement_trace(snap, ts)
        return snap

    def close(self) -> None:
        """安全释放全部按键、停止急停监听并关闭数据库连接。"""
        if self._closed:
            return
        self._closed = True
        if self._executor is not None:
            try:
                self._executor.keyboard.release_all()
            except Exception:
                pass
        if self._safety_guard is not None:
            try:
                self._safety_guard.stop_monitoring()
            except Exception:
                pass
        if self._capturer is not None:
            try:
                self._capturer.close()
            except Exception:
                pass
        if self._serial_transport is not None:
            try:
                self._serial_transport.close()
            except Exception:
                pass
        if self._trace_fp is not None:
            try:
                self._trace_fp.close()
            except Exception:
                pass
            self._trace_fp = None
        if self._db is not None:
            try:
                self._db.close()
            except Exception:
                pass
        self._initialized = False
