"""纯大世界视觉识别视频学习引擎（零 OK-script、零 PySide6、零 pynput、零大地图标记依赖）。

双通道学习逻辑：
  1. 左上角小地图定位 + 连续轨迹走廊学习：
     每抽帧经由 VisionPipeline 解算角色世界坐标与朝向；当定位置信度为 HIGH/MEDIUM 且帧间位移合理时，
     将实测走过的世界坐标栅格升级为 TerrainType.ROAD，使 A* 优先复用已验证的大世界可通行路径。
  2. 3D 大世界主画面采集物识别与拾取锚定（严禁解析大地图标记 Pins）：
     - 高置信度拾取锚定：CollectibleDetector + PickupEventTracker 检测到主画面 F 交互提示出现后消失，
       以当前 WorldCoord 沿 heading_deg 前向微调作为高置信度（>= 0.90）资源点入库；
     - 视野发现补充：连续多帧稳定检出目标材料外观时，按屏幕水平偏置估算世界坐标并上报候选资源点；
     - 通过 ResourceManager.report_discovered_node 按 merge_radius 空间去重融合并持久化。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
import json
import math
from pathlib import Path
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import cv2
import numpy as np

from core.contracts import (
    ConfidenceLevel,
    FramePacket,
    LocalizationDecision,
    NORM_HEIGHT,
    NORM_WIDTH,
    PoseEstimate,
    RecoveryState,
    WorldCoord,
)
from core.mapping import TerrainMap, TerrainType
from core.resource import ResourceManager
from core.vision.collectible_detector import (
    CollectibleDetector,
    ContactPickupTracker,
    PickupEventTracker,
)
from core.vision.frame_normalizer import FrameNormalizer
from core.vision.pipeline import VisionPipeline

PoseProviderFn = Callable[[np.ndarray, float], Tuple[PoseEstimate, LocalizationDecision]]

VIDEO_EXTENSIONS: Tuple[str, ...] = ('.mp4', '.mkv', '.flv', '.mov', '.avi')


def discover_videos_in_dir(video_dir: str | Path) -> List[Path]:
    """扫描目录中按文件名排序的本地视频文件（不递归子目录）。"""
    base = Path(video_dir)
    if not base.is_dir():
        return []
    return sorted(
        p for p in base.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    )


@dataclass(frozen=True)
class VideoLearningConfig:
    """视频学习配置。"""

    region_id: str = 'wishfield'
    sample_fps: float = 5.0
    target_materials: Tuple[str, ...] = ('stardust', 'starlight_crystal')
    merge_radius: float = 4.0
    max_step_jump_world: float = 45.0
    pickup_forward_offset_world: float = 1.8
    sighting_forward_offset_world: float = 3.5
    sighting_min_consecutive_frames: int = 2
    sighting_min_confidence: float = 0.65
    min_prompt_frames: int = 1
    confirm_absent_frames: int = 1
    auto_detect_circle: bool = True
    multiscale_enabled: bool = True
    default_minimap_center: Tuple[float, float] = (90.1, 82.0)
    default_minimap_radius: int = 51
    region_switch_lost_frames: int = 3
    lost_resync_interval: int = 5
    coarse_resync_enabled: bool = True
    coarse_scale: float = 0.25
    coarse_scale_factors: Tuple[float, ...] = (0.16, 0.22, 0.32, 0.50, 0.80)
    coarse_top_k: int = 2
    coarse_min_tpl_px: int = 14


@dataclass(frozen=True)
class VideoLearningReport:
    """单次视频学习结构化报告。"""

    video_source: str
    region_id: str
    total_video_frames: int
    sampled_frames: int
    localized_frames: int
    localization_ratio: float
    pickup_events_confirmed: int
    sighting_discoveries: int
    learned_resource_nodes: int
    learned_road_cells: int
    processing_ms: float
    exported_json_path: Optional[str] = None
    terrain_json_path: Optional[str] = None
    learned_node_ids: List[str] = field(default_factory=list)
    contact_pickups_confirmed: int = 0
    regions_detected: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'schema_version': 'video_learning_v1',
            'generated_at': datetime.now().isoformat(timespec='seconds'),
            'video_source': self.video_source,
            'region_id': self.region_id,
            'regions_detected': list(self.regions_detected),
            'total_video_frames': int(self.total_video_frames),
            'sampled_frames': int(self.sampled_frames),
            'localized_frames': int(self.localized_frames),
            'localization_ratio': round(float(self.localization_ratio), 4),
            'pickup_events_confirmed': int(self.pickup_events_confirmed),
            'contact_pickups_confirmed': int(self.contact_pickups_confirmed),
            'sighting_discoveries': int(self.sighting_discoveries),
            'learned_resource_nodes': int(self.learned_resource_nodes),
            'learned_road_cells': int(self.learned_road_cells),
            'processing_ms': round(float(self.processing_ms), 2),
            'exported_json_path': self.exported_json_path,
            'terrain_json_path': self.terrain_json_path,
            'learned_node_ids': list(self.learned_node_ids),
        }


@dataclass(frozen=True)
class MultiVideoLearningReport:
    """多集视频顺序批量学习汇总报告（累计 ROAD 走廊与跨视频空间去重统计）。"""

    region_id: str
    video_count: int
    video_sources: List[str]
    total_video_frames: int
    total_sampled_frames: int
    total_localized_frames: int
    overall_localization_ratio: float
    total_pickup_events_confirmed: int
    total_sighting_discoveries: int
    new_resource_nodes: int
    merged_duplicate_observations: int
    total_db_resource_nodes: int
    cumulative_road_cells: int
    total_processing_ms: float
    exported_json_path: Optional[str] = None
    terrain_json_path: Optional[str] = None
    per_video_reports: List[VideoLearningReport] = field(default_factory=list)
    total_contact_pickups_confirmed: int = 0
    regions_detected: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'schema_version': 'multi_video_learning_v1',
            'generated_at': datetime.now().isoformat(timespec='seconds'),
            'region_id': self.region_id,
            'regions_detected': list(self.regions_detected),
            'video_count': int(self.video_count),
            'video_sources': list(self.video_sources),
            'total_video_frames': int(self.total_video_frames),
            'total_sampled_frames': int(self.total_sampled_frames),
            'total_localized_frames': int(self.total_localized_frames),
            'overall_localization_ratio': round(float(self.overall_localization_ratio), 4),
            'total_pickup_events_confirmed': int(self.total_pickup_events_confirmed),
            'total_contact_pickups_confirmed': int(self.total_contact_pickups_confirmed),
            'total_sighting_discoveries': int(self.total_sighting_discoveries),
            'new_resource_nodes': int(self.new_resource_nodes),
            'merged_duplicate_observations': int(self.merged_duplicate_observations),
            'total_db_resource_nodes': int(self.total_db_resource_nodes),
            'cumulative_road_cells': int(self.cumulative_road_cells),
            'total_processing_ms': round(float(self.total_processing_ms), 2),
            'exported_json_path': self.exported_json_path,
            'terrain_json_path': self.terrain_json_path,
            'per_video_reports': [r.to_dict() for r in self.per_video_reports],
        }


class OpenWorldVideoLearner:
    """纯大世界视觉识别视频学习引擎（零大地图标记依赖）。"""

    def __init__(
        self,
        resource_manager: ResourceManager,
        terrain_map: TerrainMap,
        detector: CollectibleDetector,
        *,
        vision_pipeline: Optional[VisionPipeline] = None,
        pose_provider: Optional[PoseProviderFn] = None,
        region_pipelines: Optional[Dict[str, VisionPipeline]] = None,
        region_terrains: Optional[Dict[str, TerrainMap]] = None,
        config: Optional[VideoLearningConfig] = None,
    ) -> None:
        if vision_pipeline is None and pose_provider is None and not region_pipelines:
            raise ValueError('vision_pipeline、pose_provider 或 region_pipelines 至少需提供其一')
        self._rm = resource_manager
        self._terrain = terrain_map
        self._detector = detector
        self._vision = vision_pipeline
        self._pose_provider = pose_provider
        self._config = config or VideoLearningConfig()
        self._normalizer = FrameNormalizer()

        self._region_pipelines: Dict[str, VisionPipeline] = dict(region_pipelines or {})
        if self._vision is not None and self._config.region_id not in self._region_pipelines:
            self._region_pipelines[self._config.region_id] = self._vision
        self._region_terrains: Dict[str, TerrainMap] = dict(region_terrains or {})
        if self._config.region_id not in self._region_terrains:
            self._region_terrains[self._config.region_id] = self._terrain

        self._active_region_id: str = (
            self._config.region_id
            if self._config.region_id in self._region_pipelines or not self._region_pipelines
            else next(iter(self._region_pipelines.keys()))
        )
        self._consecutive_lost: int = 0
        self._has_locked_once: bool = False
        self._step_counter: int = 0
        self._last_probe_all_step: int = -10**9
        self._resync_probe_count: int = 0
        self._single_region_lost_cooldown: bool = False
        self._coarse_maps: Dict[str, Tuple[np.ndarray, float]] = self._build_coarse_region_maps()

    @property
    def resync_probe_count(self) -> int:
        """累计执行的跨区域全图重同步探测次数（用于验证失锁节流效果）。"""
        return int(self._resync_probe_count)

    def _build_coarse_region_maps(self) -> Dict[str, Tuple[np.ndarray, float]]:
        """为多区域底图按尺寸自适应预构建粗筛图：<=1280px 全景图保持 1.0x，更大底图降采样至 0.5x。"""
        coarse: Dict[str, Tuple[np.ndarray, float]] = {}
        if not self._config.coarse_resync_enabled or len(self._region_pipelines) <= 1:
            return coarse
        for rid, vp in self._region_pipelines.items():
            loc = getattr(vp, 'locator', None) or getattr(vp, '_locator', None)
            rmap = None
            if loc is not None:
                for attr in ('map_gray', '_map_gray', 'region_map_gray'):
                    cand = getattr(loc, attr, None)
                    if isinstance(cand, np.ndarray) and cand.ndim == 2:
                        rmap = cand
                        break
            if rmap is not None and min(rmap.shape[:2]) >= 120:
                if max(rmap.shape[:2]) <= 1280:
                    coarse[rid] = (rmap, 1.0)
                else:
                    sc = 0.5
                    cw = max(64, int(round(rmap.shape[1] * sc)))
                    ch = max(64, int(round(rmap.shape[0] * sc)))
                    coarse[rid] = (cv2.resize(rmap, (cw, ch), interpolation=cv2.INTER_AREA), sc)
        return coarse

    def _rank_regions_coarse(self, norm_bgr: np.ndarray) -> List[str]:
        """多尺度异构底图粗筛：同时覆盖低倍率全景底图与常规倍率底图，返回 Top-K 候选区域。"""
        if len(self._coarse_maps) < len(self._region_pipelines) or len(self._coarse_maps) <= 1:
            return list(self._region_pipelines.keys())
        cx, cy = self._config.default_minimap_center
        r = max(20, int(self._config.default_minimap_radius))
        h, w = norm_bgr.shape[:2]
        x0 = max(0, int(round(cx - r * 0.90)))
        y0 = max(0, int(round(cy - r * 0.90)))
        x1 = min(w, int(round(cx + r * 0.90)))
        y1 = min(h, int(round(cy + r * 0.90)))
        if (x1 - x0) < 24 or (y1 - y0) < 24:
            return list(self._region_pipelines.keys())
        patch_gray = cv2.cvtColor(norm_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        ph, pw = patch_gray.shape[:2]
        min_tpl = max(12, int(self._config.coarse_min_tpl_px))
        factors = self._config.coarse_scale_factors or (0.16, 0.22, 0.32, 0.50, 0.80)

        # 缓存不同像素尺寸的缩放模板，避免跨区域重复 resize
        tpl_cache: Dict[Tuple[int, int], np.ndarray] = {}
        scored: List[Tuple[float, str]] = []
        for rid, (cmap, map_scale) in self._coarse_maps.items():
            best_val = -1.0
            ch, cw = cmap.shape[:2]
            for f in factors:
                tw = int(round(pw * float(f) * map_scale))
                th = int(round(ph * float(f) * map_scale))
                if tw < min_tpl or th < min_tpl or tw >= cw - 2 or th >= ch - 2:
                    continue
                key = (tw, th)
                tpl_s = tpl_cache.get(key)
                if tpl_s is None:
                    tpl_s = cv2.resize(patch_gray, key, interpolation=cv2.INTER_AREA)
                    tpl_cache[key] = tpl_s
                try:
                    res = cv2.matchTemplate(cmap, tpl_s, cv2.TM_CCOEFF_NORMED)
                    res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
                    _, mv, _, _ = cv2.minMaxLoc(res)
                    if np.isfinite(mv) and float(mv) > best_val:
                        best_val = float(mv)
                except cv2.error:
                    continue
            scored.append((best_val, rid))
        scored.sort(key=lambda item: item[0], reverse=True)
        top_k = max(1, min(len(scored), int(self._config.coarse_top_k)))
        return [rid for _, rid in scored[:top_k]]

    @staticmethod
    def _reset_pipeline_recovery(vp: Any, *, reset_locator: bool = False) -> None:
        """隔离/重置单个区域管线的恢复状态机（可选同步重置整条定位管线），防止探测或过场锁死 CRITICAL_LOST。"""
        if reset_locator:
            reset_vp = getattr(vp, 'reset', None)
            if callable(reset_vp):
                reset_vp()
                return
        fsm = getattr(vp, 'recovery_fsm', None)
        reset_fsm = getattr(fsm, 'reset', None)
        if callable(reset_fsm):
            reset_fsm()
        if reset_locator:
            loc = getattr(vp, 'locator', None)
            reset_loc = getattr(loc, 'reset', None)
            if callable(reset_loc):
                reset_loc()

    def _build_region_terrains_export(self) -> Dict[str, Dict[str, Any]]:
        """导出各区域紧凑 ROAD 通行走廊坐标，供 visualize_learned_world.py 真实道路审计使用。"""
        out: Dict[str, Dict[str, Any]] = {}
        for rid, tmap in sorted(self._region_terrains.items()):
            ys, xs = np.where(tmap.terrain_grid == int(TerrainType.ROAD))
            road_cells: List[List[float]] = []
            for gy, gx in zip(ys.tolist(), xs.tolist()):
                wc = tmap.grid_to_world(int(gx), int(gy))
                road_cells.append([round(float(wc.x), 3), round(float(wc.y), 3)])
            if road_cells:
                out[str(rid)] = {
                    'cell_size_world': float(tmap.cell_size_world),
                    'road_cells': road_cells,
                }
        return out

    @staticmethod
    def _make_throttled_lost(ts_sec: float) -> Tuple[PoseEstimate, LocalizationDecision]:
        pose = PoseEstimate(
            coord=None,
            heading_deg=None,
            confidence_level=ConfidenceLevel.LOST,
            score=0.0,
            source='throttled_lost',
            timestamp_monotonic=float(ts_sec),
        )
        dec = LocalizationDecision(
            confidence_level=ConfidenceLevel.LOST,
            confidence_score=0.0,
            recovery_state=RecoveryState.CRITICAL_LOST,
            should_halt_movement=True,
            is_pose_trusted=False,
            recommended_action='HALT',
            reason='lost_resync_throttled',
        )
        return pose, dec

    def _localize(
        self,
        frame_bgr: np.ndarray,
        frame_idx: int,
        ts_sec: float,
        *,
        norm_bgr: Optional[np.ndarray] = None,
    ) -> Tuple[PoseEstimate, LocalizationDecision, str]:
        self._step_counter += 1
        if self._pose_provider is not None:
            pose, dec = self._pose_provider(frame_bgr, ts_sec)
            rid = pose.coord.region_id if pose.coord is not None else self._active_region_id
            return pose, dec, rid

        if norm_bgr is None:
            norm_bgr = self._normalizer.normalize(frame_bgr).frame_bgr
        h, w = frame_bgr.shape[:2]
        pkt = FramePacket(
            frame_id=frame_idx,
            timestamp_monotonic=float(ts_sec),
            raw_bgr=frame_bgr,
            norm_bgr=norm_bgr,
            raw_size=(w, h),
            client_rect=(0, 0, w, h),
            is_foreground=True,
        )

        # 单区域直通（含 CRITICAL_LOST 冷却后自动复位，防止过场/菜单永久锁死）
        if len(self._region_pipelines) <= 1:
            vp = self._region_pipelines[self._active_region_id]
            fsm = getattr(vp, 'recovery_fsm', None)
            is_critical = getattr(fsm, 'state', None) == RecoveryState.CRITICAL_LOST
            interval = max(1, int(self._config.lost_resync_interval))
            if self._single_region_lost_cooldown or is_critical:
                if not self._single_region_lost_cooldown:
                    self._single_region_lost_cooldown = True
                    self._last_probe_all_step = self._step_counter - interval
                if (self._step_counter - self._last_probe_all_step) < interval:
                    self._consecutive_lost += 1
                    pose_lost, dec_lost = self._make_throttled_lost(ts_sec)
                    return pose_lost, dec_lost, self._active_region_id
                self._last_probe_all_step = self._step_counter
                self._resync_probe_count += 1
                self._reset_pipeline_recovery(vp, reset_locator=True)

            res = vp.process_frame(pkt)
            trusted = (
                res.pose.coord is not None
                and res.pose.confidence_level in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM)
                and res.decision.is_pose_trusted
            )
            if trusted:
                self._single_region_lost_cooldown = False
                self._consecutive_lost = 0
            else:
                self._consecutive_lost += 1
                if res.decision.recovery_state == RecoveryState.CRITICAL_LOST:
                    self._single_region_lost_cooldown = True
                    self._last_probe_all_step = self._step_counter
            return res.pose, res.decision, self._active_region_id

        # 多区域模式：已锁定时优先仅跟踪当前活动区域；失锁达阈值或进入 CRITICAL_LOST 后跨区重同步
        active_vp_curr = self._region_pipelines[self._active_region_id]
        active_is_critical = (
            getattr(getattr(active_vp_curr, 'recovery_fsm', None), 'state', None)
            == RecoveryState.CRITICAL_LOST
        )
        need_probe_all = (
            (not self._has_locked_once)
            or (self._consecutive_lost >= max(1, int(self._config.region_switch_lost_frames)))
            or active_is_critical
        )
        if not need_probe_all:
            active_vp = self._region_pipelines[self._active_region_id]
            res = active_vp.process_frame(pkt)
            trusted = (
                res.pose.coord is not None
                and res.pose.confidence_level in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM)
                and res.decision.is_pose_trusted
            )
            if trusted:
                self._consecutive_lost = 0
                return res.pose, res.decision, self._active_region_id
            self._consecutive_lost += 1
            if self._consecutive_lost < max(1, int(self._config.region_switch_lost_frames)):
                return res.pose, res.decision, self._active_region_id

        # 失锁重同步节流：连续处于 LOST 时按 lost_resync_interval 间隔执行跨区重同步
        interval = max(1, int(self._config.lost_resync_interval))
        if self._consecutive_lost > 0 and (self._step_counter - self._last_probe_all_step) < interval:
            self._consecutive_lost += 1
            pose_lost, dec_lost = self._make_throttled_lost(ts_sec)
            return pose_lost, dec_lost, self._active_region_id

        # 粗-精两级候选区域择优重同步（区域粘性优先：已锁定区域先校验，失败后再评估粗筛 Top-2）
        self._last_probe_all_step = self._step_counter
        self._resync_probe_count += 1

        checked: Set[str] = set()
        if self._has_locked_once and self._active_region_id in self._region_pipelines:
            sticky_vp = self._region_pipelines[self._active_region_id]
            self._reset_pipeline_recovery(sticky_vp, reset_locator=True)
            sticky_res = sticky_vp.process_frame(pkt)
            checked.add(self._active_region_id)
            sticky_trusted = (
                sticky_res.pose.coord is not None
                and sticky_res.pose.confidence_level in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM)
                and sticky_res.decision.is_pose_trusted
            )
            if sticky_trusted:
                self._consecutive_lost = 0
                return sticky_res.pose, sticky_res.decision, self._active_region_id
            self._reset_pipeline_recovery(sticky_vp, reset_locator=False)

        candidate_rids = self._rank_regions_coarse(norm_bgr)
        best_rid = self._active_region_id
        best_res = None
        best_score = -1.0
        probed_rids: List[str] = []
        for rid in candidate_rids:
            if rid in checked:
                continue
            vp = self._region_pipelines[rid]
            self._reset_pipeline_recovery(vp, reset_locator=True)
            cand_res = vp.process_frame(pkt)
            probed_rids.append(rid)
            cand_trusted = (
                cand_res.pose.coord is not None
                and cand_res.pose.confidence_level in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM)
                and cand_res.decision.is_pose_trusted
            )
            if not cand_trusted:
                self._reset_pipeline_recovery(vp, reset_locator=False)
            cand_score = float(cand_res.pose.score) if cand_trusted else -1.0
            if best_res is None or cand_score > best_score:
                best_score = cand_score
                best_res = cand_res
                best_rid = rid

        # 未被选中的候选区域清空恢复状态机，避免残留非匹配探测导致后续锁死 CRITICAL_LOST
        for rid in probed_rids:
            if rid != best_rid or best_score < 0.0:
                self._reset_pipeline_recovery(self._region_pipelines[rid], reset_locator=False)

        if best_res is None:
            pose_lost, dec_lost = self._make_throttled_lost(ts_sec)
            self._consecutive_lost += 1
            return pose_lost, dec_lost, self._active_region_id

        if best_score >= 0.0:
            self._active_region_id = best_rid
            self._has_locked_once = True
            self._consecutive_lost = 0
        else:
            self._consecutive_lost += 1
        return best_res.pose, best_res.decision, self._active_region_id

    def _project_world_offset(
        self,
        coord: WorldCoord,
        heading_deg: float,
        forward_dist: float,
        lateral_offset: float = 0.0,
    ) -> WorldCoord:
        # 全局坐标约定：+x 东，+y 南，heading 东=0° 北=+90° 逆时针为正
        rad = math.radians(heading_deg)
        fwd_x, fwd_y = math.cos(rad), -math.sin(rad)
        right_x, right_y = math.sin(rad), math.cos(rad)
        nx = float(coord.x) + forward_dist * fwd_x + lateral_offset * right_x
        ny = float(coord.y) + forward_dist * fwd_y + lateral_offset * right_y
        return WorldCoord(
            region_id=coord.region_id,
            x=nx,
            y=ny,
            layer=coord.layer,
            coord_space=coord.coord_space,
        )

    def _mark_corridor_road(
        self,
        prev_coord: Optional[WorldCoord],
        cur_coord: WorldCoord,
        learned_cells: Set[Tuple[str, int, int]],
    ) -> None:
        tmap = self._region_terrains.get(cur_coord.region_id, self._terrain)
        if cur_coord.region_id != tmap.region_id:
            return
        cur_cell = tmap.world_to_grid(cur_coord)
        if not tmap.in_bounds(cur_cell[0], cur_cell[1]):
            return
        if prev_coord is None or prev_coord.region_id != cur_coord.region_id:
            tmap.set_cell_terrain(cur_cell[0], cur_cell[1], TerrainType.ROAD)
            learned_cells.add((cur_coord.region_id, cur_cell[0], cur_cell[1]))
            return

        dist = math.hypot(cur_coord.x - prev_coord.x, cur_coord.y - prev_coord.y)
        if dist > self._config.max_step_jump_world:
            # 异常跳变/传送：仅记录当前格，不连线污染中间障碍
            tmap.set_cell_terrain(cur_cell[0], cur_cell[1], TerrainType.ROAD)
            learned_cells.add((cur_coord.region_id, cur_cell[0], cur_cell[1]))
            return

        steps = max(1, int(math.ceil(dist / max(0.5, tmap.cell_size_world * 0.5))))
        for i in range(steps + 1):
            t = i / float(steps)
            wx = prev_coord.x + (cur_coord.x - prev_coord.x) * t
            wy = prev_coord.y + (cur_coord.y - prev_coord.y) * t
            wc = WorldCoord(region_id=cur_coord.region_id, x=wx, y=wy)
            cell = tmap.world_to_grid(wc)
            if tmap.in_bounds(cell[0], cell[1]):
                tmap.set_cell_terrain(cell[0], cell[1], TerrainType.ROAD)
                learned_cells.add((cur_coord.region_id, cell[0], cell[1]))

    def learn_from_frames(
        self,
        frames: Iterable[Tuple[float, np.ndarray]],
        *,
        video_source: str = '<memory_frames>',
        total_video_frames: Optional[int] = None,
        expected_sampled_frames: Optional[int] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        export_json_path: Optional[str | Path] = None,
        terrain_json_path: Optional[str | Path] = None,
    ) -> VideoLearningReport:
        """从内存帧序列 (timestamp_sec, frame_bgr) 执行纯大世界视觉学习。"""
        t0 = time.perf_counter()
        allowed_mats = set(self._config.target_materials)
        fallback_mat = self._config.target_materials[0] if self._config.target_materials else 'stardust'
        pickup_tracker = PickupEventTracker(
            min_prompt_frames=self._config.min_prompt_frames,
            confirm_absent_frames=self._config.confirm_absent_frames,
        )
        contact_tracker = ContactPickupTracker(
            min_approach_frames=1,
            confirm_absent_frames=1,
        )

        sampled = 0
        localized = 0
        pickup_confirmed = 0
        contact_pickups_confirmed = 0
        sighting_discoveries = 0
        learned_cells: Set[Tuple[str, int, int]] = set()
        learned_node_ids: Set[str] = set()
        regions_detected: Set[str] = set()

        prev_coord: Optional[WorldCoord] = None
        last_trusted_pose: Optional[PoseEstimate] = None
        sighting_streak_mat: Optional[str] = None
        sighting_streak_count: int = 0
        sighting_reported_for_streak: bool = False
        base_now = time.time()
        next_progress_pct = 10

        for idx, (ts_sec, frame_bgr) in enumerate(frames, start=1):
            sampled += 1
            norm_bgr = self._normalizer.normalize(frame_bgr).frame_bgr
            pose, decision, active_rid = self._localize(frame_bgr, idx, ts_sec, norm_bgr=norm_bgr)
            trusted = (
                pose.coord is not None
                and pose.confidence_level in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM)
                and decision.is_pose_trusted
            )
            if trusted and pose.coord is not None:
                localized += 1
                regions_detected.add(pose.coord.region_id)
                self._mark_corridor_road(prev_coord, pose.coord, learned_cells)
                prev_coord = pose.coord
                last_trusted_pose = pose

            # 3D 主画面采集物与 F 交互提示检测 + 无 F 提示触碰吸收检测（复用单次归一化帧，严禁解析大地图标记）
            det = self._detector.detect(norm_bgr, target_materials=allowed_mats or None)
            pickup_sig = pickup_tracker.update(det, fallback_material=fallback_mat)
            contact_sig = contact_tracker.update(det, target_materials=allowed_mats or None)

            anchor_pose = pose if (trusted and pose.coord is not None) else last_trusted_pose
            if pickup_sig.triggered and anchor_pose is not None and anchor_pose.coord is not None:
                mat = pickup_sig.material_type
                if not mat or (allowed_mats and mat not in allowed_mats):
                    mat = fallback_mat
                hdg = float(anchor_pose.heading_deg if anchor_pose.heading_deg is not None else 0.0)
                est_coord = self._project_world_offset(
                    anchor_pose.coord,
                    heading_deg=hdg,
                    forward_dist=self._config.pickup_forward_offset_world,
                )
                node = self._rm.report_discovered_node(
                    material_type=mat,
                    coord=est_coord,
                    confidence=max(0.90, pickup_sig.confidence),
                    merge_radius=self._config.merge_radius,
                    expected_yield=1,
                    source='video_open_world_pickup',
                    now_ts=base_now + ts_sec,
                    metadata={'video_source': video_source, 'anchor': 'prompt_pickup'},
                )
                learned_node_ids.add(node.node_id)
                pickup_confirmed += 1
            elif contact_sig.triggered and anchor_pose is not None and anchor_pose.coord is not None:
                mat = contact_sig.material_type or fallback_mat
                hdg = float(anchor_pose.heading_deg if anchor_pose.heading_deg is not None else 0.0)
                est_coord = self._project_world_offset(
                    anchor_pose.coord,
                    heading_deg=hdg,
                    forward_dist=self._config.pickup_forward_offset_world,
                )
                node = self._rm.report_discovered_node(
                    material_type=mat,
                    coord=est_coord,
                    confidence=max(0.88, contact_sig.confidence),
                    merge_radius=self._config.merge_radius,
                    expected_yield=1,
                    source='video_open_world_contact_pickup',
                    now_ts=base_now + ts_sec,
                    metadata={'video_source': video_source, 'anchor': 'contact_absorb'},
                )
                learned_node_ids.add(node.node_id)
                contact_pickups_confirmed += 1

            # 视野稳定多帧发现补充
            if (
                det.detected
                and det.material_type is not None
                and (not allowed_mats or det.material_type in allowed_mats)
                and det.confidence >= self._config.sighting_min_confidence
                and trusted
                and pose.coord is not None
            ):
                if det.material_type == sighting_streak_mat:
                    sighting_streak_count += 1
                else:
                    sighting_streak_mat = det.material_type
                    sighting_streak_count = 1
                    sighting_reported_for_streak = False

                if (
                    sighting_streak_count >= self._config.sighting_min_consecutive_frames
                    and not sighting_reported_for_streak
                ):
                    hdg = float(pose.heading_deg if pose.heading_deg is not None else 0.0)
                    lateral = 0.0
                    if det.center_norm is not None:
                        # 屏幕水平偏置映射为轻微横向世界坐标修正
                        lateral = ((det.center_norm[0] - NORM_WIDTH * 0.5) / (NORM_WIDTH * 0.5)) * 2.5
                    est_coord = self._project_world_offset(
                        pose.coord,
                        heading_deg=hdg,
                        forward_dist=self._config.sighting_forward_offset_world,
                        lateral_offset=lateral,
                    )
                    node = self._rm.report_discovered_node(
                        material_type=det.material_type,
                        coord=est_coord,
                        confidence=min(0.88, float(det.confidence)),
                        merge_radius=self._config.merge_radius,
                        expected_yield=1,
                        source='video_open_world_sighting',
                        now_ts=base_now + ts_sec,
                        metadata={'video_source': video_source, 'anchor': 'visual_sighting'},
                    )
                    learned_node_ids.add(node.node_id)
                    sighting_discoveries += 1
                    sighting_reported_for_streak = True
            else:
                sighting_streak_mat = None
                sighting_streak_count = 0
                sighting_reported_for_streak = False

            if progress_callback is not None and expected_sampled_frames and expected_sampled_frames > 0:
                pct = int((sampled * 100) / expected_sampled_frames)
                if pct >= next_progress_pct:
                    while next_progress_pct <= pct:
                        next_progress_pct += 10
                    progress_callback({
                        'video_source': str(video_source),
                        'percent': min(100, pct),
                        'sampled_frames': sampled,
                        'expected_sampled_frames': int(expected_sampled_frames),
                        'localized_frames': localized,
                        'localization_ratio': round(localized / float(max(1, sampled)), 4),
                        'contact_pickups_confirmed': contact_pickups_confirmed,
                        'elapsed_sec': round(time.perf_counter() - t0, 2),
                    })

        saved_terrain_str: Optional[str] = None
        if terrain_json_path is not None:
            tp = Path(terrain_json_path)
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(
                json.dumps(self._terrain.to_dict(), ensure_ascii=False),
                encoding='utf-8',
            )
            saved_terrain_str = str(tp)

        saved_export_str: Optional[str] = None
        if export_json_path is not None:
            ep = Path(export_json_path)
            ep.parent.mkdir(parents=True, exist_ok=True)
            nodes = self._rm.query_nodes(
                region_id=None if len(self._region_pipelines) > 1 else self._config.region_id
            )
            export_payload = {
                'schema_version': 'learned_world_v1',
                'region_id': self._config.region_id,
                'regions_detected': sorted(regions_detected) or [self._config.region_id],
                'video_source': video_source,
                'learned_road_cells': len(learned_cells),
                'region_terrains': self._build_region_terrains_export(),
                'resources': [
                    {
                        'node_id': n.node_id,
                        'material_type': n.material_type,
                        'region_id': n.region_id,
                        'x': round(float(n.coord.x), 3),
                        'y': round(float(n.coord.y), 3),
                        'est_qty': int(n.est_qty),
                        'confidence': round(float(n.confidence), 4),
                        'source': n.source,
                    }
                    for n in nodes
                ],
            }
            ep.write_text(json.dumps(export_payload, ensure_ascii=False, indent=2), encoding='utf-8')
            saved_export_str = str(ep)

        total_frames = sampled if total_video_frames is None else int(total_video_frames)
        loc_ratio = (localized / float(sampled)) if sampled > 0 else 0.0
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        return VideoLearningReport(
            video_source=str(video_source),
            region_id=self._config.region_id,
            total_video_frames=total_frames,
            sampled_frames=sampled,
            localized_frames=localized,
            localization_ratio=loc_ratio,
            pickup_events_confirmed=pickup_confirmed,
            sighting_discoveries=sighting_discoveries,
            learned_resource_nodes=len(learned_node_ids),
            learned_road_cells=len(learned_cells),
            processing_ms=elapsed_ms,
            exported_json_path=saved_export_str,
            terrain_json_path=saved_terrain_str,
            learned_node_ids=sorted(learned_node_ids),
            contact_pickups_confirmed=contact_pickups_confirmed,
            regions_detected=sorted(regions_detected),
        )

    def learn_from_video(
        self,
        video_path: str | Path,
        *,
        export_json_path: Optional[str | Path] = None,
        terrain_json_path: Optional[str | Path] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> VideoLearningReport:
        """读取本地视频文件按 sample_fps 抽帧并执行大世界视觉学习。"""
        vpath = Path(video_path)
        if not vpath.is_file():
            raise FileNotFoundError(f'视频文件不存在: {vpath}')

        cap = cv2.VideoCapture(str(vpath))
        if not cap.isOpened():
            raise RuntimeError(f'无法打开视频文件: {vpath}')

        native_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if native_fps <= 0.0 or not math.isfinite(native_fps):
            native_fps = 30.0
        sample_fps = max(0.5, float(self._config.sample_fps))
        stride = max(1, int(round(native_fps / sample_fps)))
        raw_frame_count = int(round(float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)))
        expected_sampled = (
            (raw_frame_count + stride - 1) // stride if raw_frame_count > 0 else None
        )

        # 每段新视频开始前重置跟踪/节流状态，避免前集失锁态拖累后续视频冷启动
        self._consecutive_lost = 0
        self._has_locked_once = False
        self._last_probe_all_step = -10**9
        self._single_region_lost_cooldown = False
        for vp in self._region_pipelines.values():
            reset_fn = getattr(vp, 'reset', None)
            if callable(reset_fn):
                reset_fn()

        stream_stats = {'total_frames': 0}

        def _stream_sampled_frames() -> Iterable[Tuple[float, np.ndarray]]:
            frame_idx = 0
            try:
                while True:
                    if frame_idx % stride == 0:
                        ok, frame = cap.read()
                        if not ok or frame is None:
                            break
                        yield (frame_idx / native_fps, frame)
                    else:
                        if not cap.grab():
                            break
                    frame_idx += 1
            finally:
                stream_stats['total_frames'] = frame_idx
                cap.release()

        try:
            report = self.learn_from_frames(
                _stream_sampled_frames(),
                video_source=str(vpath),
                total_video_frames=None,
                expected_sampled_frames=expected_sampled,
                progress_callback=progress_callback,
                export_json_path=export_json_path,
                terrain_json_path=terrain_json_path,
            )
        finally:
            cap.release()

        return replace(report, total_video_frames=int(stream_stats['total_frames']))

    def learn_from_videos(
        self,
        video_paths: Sequence[str | Path],
        *,
        export_json_path: Optional[str | Path] = None,
        terrain_json_path: Optional[str | Path] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> MultiVideoLearningReport:
        """按顺序连续学习多集跑图视频，持续累积 ROAD 走廊并跨视频空间聚类去重。"""
        t0 = time.perf_counter()
        resolved_paths = [Path(p) for p in video_paths]
        query_rid = None if len(self._region_pipelines) > 1 else self._config.region_id
        existing_before_ids = {
            n.node_id for n in self._rm.query_nodes(region_id=query_rid)
        }

        per_reports: List[VideoLearningReport] = []
        for vp in resolved_paths:
            rep = self.learn_from_video(
                vp,
                export_json_path=None,
                terrain_json_path=None,
                progress_callback=progress_callback,
            )
            per_reports.append(rep)

        after_nodes = self._rm.query_nodes(region_id=query_rid)
        after_ids = {n.node_id for n in after_nodes}
        new_nodes_count = len(after_ids - existing_before_ids)

        total_video_frames = sum(r.total_video_frames for r in per_reports)
        total_sampled = sum(r.sampled_frames for r in per_reports)
        total_localized = sum(r.localized_frames for r in per_reports)
        total_pickups = sum(r.pickup_events_confirmed for r in per_reports)
        total_contact_pickups = sum(r.contact_pickups_confirmed for r in per_reports)
        total_sightings = sum(r.sighting_discoveries for r in per_reports)
        total_observations = total_pickups + total_contact_pickups + total_sightings
        merged_duplicates = max(0, total_observations - new_nodes_count)
        cumulative_road_cells = sum(
            int(np.sum(tmap.terrain_grid == int(TerrainType.ROAD)))
            for tmap in self._region_terrains.values()
        )
        all_regions_detected = sorted({rid for r in per_reports for rid in r.regions_detected})
        overall_loc_ratio = (total_localized / float(total_sampled)) if total_sampled > 0 else 0.0

        saved_terrain_str: Optional[str] = None
        if terrain_json_path is not None:
            tp = Path(terrain_json_path)
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(
                json.dumps(self._terrain.to_dict(), ensure_ascii=False),
                encoding='utf-8',
            )
            saved_terrain_str = str(tp)

        saved_export_str: Optional[str] = None
        if export_json_path is not None:
            ep = Path(export_json_path)
            ep.parent.mkdir(parents=True, exist_ok=True)
            export_payload = {
                'schema_version': 'learned_world_v1',
                'region_id': self._config.region_id,
                'regions_detected': all_regions_detected or [self._config.region_id],
                'video_sources': [str(p) for p in resolved_paths],
                'learned_road_cells': cumulative_road_cells,
                'region_terrains': self._build_region_terrains_export(),
                'resources': [
                    {
                        'node_id': n.node_id,
                        'material_type': n.material_type,
                        'region_id': n.region_id,
                        'x': round(float(n.coord.x), 3),
                        'y': round(float(n.coord.y), 3),
                        'est_qty': int(n.est_qty),
                        'confidence': round(float(n.confidence), 4),
                        'source': n.source,
                        'observations': int(n.metadata.get('observations', 1)),
                    }
                    for n in after_nodes
                ],
            }
            ep.write_text(json.dumps(export_payload, ensure_ascii=False, indent=2), encoding='utf-8')
            saved_export_str = str(ep)

        return MultiVideoLearningReport(
            region_id=self._config.region_id,
            video_count=len(resolved_paths),
            video_sources=[str(p) for p in resolved_paths],
            total_video_frames=total_video_frames,
            total_sampled_frames=total_sampled,
            total_localized_frames=total_localized,
            overall_localization_ratio=overall_loc_ratio,
            total_pickup_events_confirmed=total_pickups,
            total_sighting_discoveries=total_sightings,
            new_resource_nodes=new_nodes_count,
            merged_duplicate_observations=merged_duplicates,
            total_db_resource_nodes=len(after_nodes),
            cumulative_road_cells=cumulative_road_cells,
            total_processing_ms=(time.perf_counter() - t0) * 1000.0,
            exported_json_path=saved_export_str,
            terrain_json_path=saved_terrain_str,
            per_video_reports=per_reports,
            total_contact_pickups_confirmed=total_contact_pickups,
            regions_detected=all_regions_detected,
        )
