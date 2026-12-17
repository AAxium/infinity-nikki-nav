"""采集物与拾取交互提示视觉检测器（纯 OpenCV + NumPy，零 OK-script 依赖）。

所有内部检测均统一在 960×540 归一化坐标系下执行：
  - 支持多材料 HSV + 形态学 + 轮廓几何特征 Profile 注册与扩展；
  - 支持屏幕中右拾取交互提示（F 键高亮徽标/提示框）局部 ROI 检测；
  - 对全黑、全白过曝或大地图遮挡等异常画面自动安全返回空结果，防止误报。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import time
from typing import Collection, Dict, List, Optional, Tuple

import cv2
import numpy as np

from core.contracts import NORM_HEIGHT, NORM_WIDTH
from core.reference_frame import load_reference


@dataclass(frozen=True)
class MaterialVisualProfile:
    """单类可采集材料的 HSV 与轮廓几何视觉特征定义。"""

    material_type: str
    hsv_low: Tuple[int, int, int]
    hsv_high: Tuple[int, int, int]
    min_area_px: float = 24.0
    max_area_px: float = 6000.0
    min_v_peak: int = 180


DEFAULT_MATERIAL_PROFILES: Dict[str, MaterialVisualProfile] = {
    'stardust': MaterialVisualProfile(
        material_type='stardust',
        hsv_low=(125, 65, 165),
        hsv_high=(172, 255, 255),
        min_area_px=24.0,
        max_area_px=6000.0,
        min_v_peak=180,
    ),
    'starlight_crystal': MaterialVisualProfile(
        material_type='starlight_crystal',
        hsv_low=(85, 70, 175),
        hsv_high=(122, 255, 255),
        min_area_px=24.0,
        max_area_px=6000.0,
        min_v_peak=185,
    ),
    'blossoms': MaterialVisualProfile(
        material_type='blossoms',
        hsv_low=(16, 85, 170),
        hsv_high=(38, 255, 255),
        min_area_px=24.0,
        max_area_px=6000.0,
        min_v_peak=175,
    ),
}


@dataclass(frozen=True)
class CollectibleDetectorConfig:
    """采集物与交互提示检测器配置（960×540 归一化坐标系）。"""

    norm_size: Tuple[int, int] = (NORM_WIDTH, NORM_HEIGHT)
    search_roi_norm: Tuple[int, int, int, int] = (220, 150, 740, 455)
    prompt_roi_norm: Tuple[int, int, int, int] = (540, 220, 770, 380)
    min_confidence: float = 0.35
    dark_v_max: float = 8.0
    overexposed_v_min: float = 242.0
    overexposed_ratio_max: float = 0.85


@dataclass(frozen=True)
class CollectibleDetection:
    """单帧采集物与交互提示检测结果。"""

    detected: bool
    material_type: Optional[str]
    prompt_visible: bool
    confidence: float
    center_norm: Optional[Tuple[float, float]] = None
    bbox_norm: Optional[Tuple[float, float, float, float]] = None
    processing_ms: float = 0.0
    reason: str = ''


@dataclass(frozen=True)
class PickupReceipt:
    """固定区域内带材料名和数量的独立拾取提示。"""

    region: tuple
    patch: np.ndarray
    quantity: int

    @classmethod
    def load(cls, root, spec):
        x, y, w, h = spec['rect']
        qty = spec['quantity']
        if (
            not all(type(v) is int for v in (x, y, w, h, qty))
            or qty < 1
            or min(x, y) < 0
            or min(w, h) < 8
            or x + w > 960
            or y + h > 540
        ):
            raise ValueError('拾取回执范围或数量无效')
        frame = load_reference(root / spec['file'])
        region = np.s_[y : y + h, x : x + w]
        patch = frame[region].copy()
        if patch.std(axis=(0, 1)).max() < 12:
            raise ValueError('拾取回执缺少纹理')
        return cls(region, patch, qty)

    def matches(self, frame):
        if frame.shape != (540, 960, 3):
            return False
        roi = frame[self.region]
        diff = cv2.absdiff(roi, self.patch)
        return (
            diff.mean() < 8
            and np.mean(diff > 40) < 0.015
            and cv2.matchTemplate(roi, self.patch, cv2.TM_CCOEFF_NORMED)[0, 0] >= 0.97
        )


class CollectibleDetector:
    """960×540 归一化采集物与 F 键拾取提示视觉检测器。"""

    def __init__(
        self,
        config: Optional[CollectibleDetectorConfig] = None,
        profiles: Optional[Dict[str, MaterialVisualProfile]] = None,
    ) -> None:
        self.receipts: dict[str, PickupReceipt] = {}
        self._config: CollectibleDetectorConfig = config or CollectibleDetectorConfig()
        self._profiles: Dict[str, MaterialVisualProfile] = dict(DEFAULT_MATERIAL_PROFILES)
        if profiles:
            self._profiles.update(profiles)
        self._morph_kernel = np.ones((3, 3), dtype=np.uint8)

    @property
    def config(self) -> CollectibleDetectorConfig:
        return self._config

    def register_profile(self, profile: MaterialVisualProfile) -> None:
        self._profiles[profile.material_type] = profile

    def _normalize_frame(self, frame_bgr: np.ndarray) -> np.ndarray:
        arr = np.asarray(frame_bgr)
        if arr.ndim != 3 or arr.shape[2] != 3:
            raise ValueError(f'输入帧必须为 HxWx3 BGR 图像: {arr.shape}')
        w, h = self._config.norm_size
        if arr.shape[1] != w or arr.shape[0] != h:
            arr = cv2.resize(arr, (w, h), interpolation=cv2.INTER_AREA)
        return arr

    def _is_abnormal_screen(self, hsv: np.ndarray) -> Tuple[bool, str]:
        v = hsv[:, :, 2]
        mean_v = float(np.mean(v))
        if mean_v <= self._config.dark_v_max:
            return True, 'black_screen'
        over_ratio = float(np.mean(v >= 245))
        if mean_v >= self._config.overexposed_v_min or over_ratio >= self._config.overexposed_ratio_max:
            return True, 'overexposed_screen'
        return False, ''

    def _is_abnormal_bgr(self, norm_bgr: np.ndarray) -> Tuple[bool, str]:
        """利用 V = max(B, G, R) 在步进采样上快速检测黑屏/过曝，避免全帧 BGR2HSV 转换。"""
        v = norm_bgr[::2, ::2].max(axis=2)
        mean_v = float(np.mean(v))
        if mean_v <= self._config.dark_v_max:
            return True, 'black_screen'
        over_ratio = float(np.mean(v >= 245))
        if mean_v >= self._config.overexposed_v_min or over_ratio >= self._config.overexposed_ratio_max:
            return True, 'overexposed_screen'
        return False, ''

    def _detect_interact_prompt(
        self,
        hsv: np.ndarray,
        origin: Tuple[int, int] = (0, 0),
    ) -> Tuple[bool, float]:
        """检测屏幕中右侧 F 键拾取交互提示框（深色半透底 + 高亮白/金色键帽徽标）。"""
        ox, oy = int(origin[0]), int(origin[1])
        x0, y0, x1, y1 = self._config.prompt_roi_norm
        roi = hsv[max(0, y0 - oy):max(0, y1 - oy), max(0, x0 - ox):max(0, x1 - ox)]
        if roi.size == 0:
            return False, 0.0

        # 高亮键帽/文字掩膜（低饱和高亮度白字或金边）
        bright_white = cv2.inRange(roi, (0, 0, 215), (179, 55, 255))
        bright_gold = cv2.inRange(roi, (14, 90, 200), (36, 255, 255))
        bright = cv2.bitwise_or(bright_white, bright_gold)
        bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, self._morph_kernel)

        # 深色交互底框掩膜（拾取条为深色半透矩形胶囊，大地图背景无此高对比胶囊）
        dark_pill = cv2.inRange(roi, (0, 0, 0), (179, 130, 85))
        dark_pill = cv2.morphologyEx(dark_pill, cv2.MORPH_CLOSE, np.ones((5, 5), dtype=np.uint8))

        contours, _ = cv2.findContours(dark_pill, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best_score = 0.0
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            if not (240.0 <= area <= 5200.0):
                continue
            bx, by, bw, bh = cv2.boundingRect(cnt)
            if bh <= 10 or bw <= 24:
                continue
            aspect = bw / float(bh)
            if not (1.6 <= aspect <= 8.0):
                continue
            fill_ratio = area / float(bw * bh)
            if fill_ratio < 0.65:
                continue

            sub_bright = bright[by:by + bh, bx:bx + bw]
            bright_ratio = float(np.mean(sub_bright > 0))
            # 拾取提示胶囊内部既有键帽/文字高亮（5%~55%），又不会全亮
            if 0.05 <= bright_ratio <= 0.55:
                score = min(1.0, 0.55 + bright_ratio * 1.2)
                if score > best_score:
                    best_score = score

        return (best_score >= 0.60), best_score

    def _detect_material_in_roi(
        self,
        hsv: np.ndarray,
        profiles: List[MaterialVisualProfile],
        origin: Tuple[int, int] = (0, 0),
    ) -> Tuple[bool, Optional[str], float, Optional[Tuple[float, float]], Optional[Tuple[float, float, float, float]]]:
        ox, oy = int(origin[0]), int(origin[1])
        x0, y0, x1, y1 = self._config.search_roi_norm
        roi = hsv[max(0, y0 - oy):max(0, y1 - oy), max(0, x0 - ox):max(0, x1 - ox)]
        if roi.size == 0:
            return False, None, 0.0, None, None

        best_conf = 0.0
        best_mat: Optional[str] = None
        best_center: Optional[Tuple[float, float]] = None
        best_bbox: Optional[Tuple[float, float, float, float]] = None

        for prof in profiles:
            mask = cv2.inRange(
                roi,
                np.array(prof.hsv_low, dtype=np.uint8),
                np.array(prof.hsv_high, dtype=np.uint8),
            )
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._morph_kernel)
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self._morph_kernel)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in contours:
                area = float(cv2.contourArea(cnt))
                if not (prof.min_area_px <= area <= prof.max_area_px):
                    continue
                bx, by, bw, bh = cv2.boundingRect(cnt)
                if bw <= 2 or bh <= 2:
                    continue
                aspect = max(bw, bh) / float(max(1, min(bw, bh)))
                if aspect > 6.0:
                    continue
                v_patch = roi[by:by + bh, bx:bx + bw, 2]
                v_peak = int(np.max(v_patch)) if v_patch.size > 0 else 0
                if v_peak < prof.min_v_peak:
                    continue

                area_score = min(1.0, area / 220.0)
                v_denom = max(1.0, 255.0 - float(prof.min_v_peak))
                v_score = max(0.0, min(1.0, float(v_peak - prof.min_v_peak) / v_denom))
                conf = float(min(1.0, 0.45 * area_score + 0.55 * v_score))
                if conf > best_conf:
                    best_conf = conf
                    best_mat = prof.material_type
                    best_center = (float(x0 + bx + bw * 0.5), float(y0 + by + bh * 0.5))
                    best_bbox = (float(x0 + bx), float(y0 + by), float(bw), float(bh))

        if best_conf >= self._config.min_confidence and best_mat is not None:
            return True, best_mat, best_conf, best_center, best_bbox
        return False, None, best_conf, None, None

    def detect(
        self,
        frame_bgr: np.ndarray,
        target_material: Optional[str] = None,
        target_materials: Optional[Collection[str]] = None,
    ) -> CollectibleDetection:
        """检测单帧画面中的目标采集物与 F 键交互提示。"""
        t0 = time.perf_counter()
        norm_bgr = self._normalize_frame(frame_bgr)

        abnormal, ab_reason = self._is_abnormal_bgr(norm_bgr)
        if abnormal:
            return CollectibleDetection(
                detected=False,
                material_type=None,
                prompt_visible=False,
                confidence=0.0,
                processing_ms=(time.perf_counter() - t0) * 1000.0,
                reason=ab_reason,
            )

        # 仅对 search_roi_norm 与 prompt_roi_norm 的包围并集做 BGR->HSV 转换（减少 ~68% 像素开销）
        nh, nw = norm_bgr.shape[:2]
        sx0, sy0, sx1, sy1 = self._config.search_roi_norm
        px0, py0, px1, py1 = self._config.prompt_roi_norm
        ux0 = max(0, min(sx0, px0))
        uy0 = max(0, min(sy0, py0))
        ux1 = min(nw, max(sx1, px1))
        uy1 = min(nh, max(sy1, py1))
        if ux1 > ux0 and uy1 > uy0:
            union_hsv = cv2.cvtColor(norm_bgr[uy0:uy1, ux0:ux1], cv2.COLOR_BGR2HSV)
            roi_origin = (ux0, uy0)
        else:
            union_hsv = np.empty((0, 0, 3), dtype=np.uint8)
            roi_origin = (0, 0)

        prompt_vis, prompt_score = self._detect_interact_prompt(union_hsv, origin=roi_origin)

        if target_materials is not None:
            allowed = {str(m) for m in target_materials if m}
            if target_material is not None:
                profiles = (
                    [self._profiles[target_material]]
                    if (target_material in self._profiles and target_material in allowed)
                    else []
                )
            else:
                profiles = [p for name, p in self._profiles.items() if name in allowed]
        elif target_material is not None and target_material in self._profiles:
            profiles = [self._profiles[target_material]]
        else:
            profiles = list(self._profiles.values())

        mat_found, mat_type, mat_conf, center, bbox = self._detect_material_in_roi(
            union_hsv, profiles, origin=roi_origin
        )
        final_conf = max(mat_conf, prompt_score if prompt_vis else 0.0)
        detected = mat_found or prompt_vis
        if not mat_found and prompt_vis:
            mat_type = target_material

        return CollectibleDetection(
            detected=detected,
            material_type=mat_type if detected else None,
            prompt_visible=prompt_vis,
            confidence=round(final_conf, 4) if detected else 0.0,
            center_norm=center,
            bbox_norm=bbox,
            processing_ms=(time.perf_counter() - t0) * 1000.0,
            reason='detected' if detected else 'not_found',
        )

    @classmethod
    def from_profiles_json(
        cls,
        json_path: str | Path,
        config: Optional[CollectibleDetectorConfig] = None,
    ) -> 'CollectibleDetector':
        """从 JSON 配置文件加载多材料视觉特征并构造 CollectibleDetector。"""
        profiles = load_profiles_from_json(json_path)
        detector = cls(config=config, profiles=profiles)
        path = Path(json_path)
        if path.is_file():
            raw = json.loads(path.read_text(encoding='utf-8'))
            items = raw.get('profiles') if isinstance(raw, dict) else None
            if not isinstance(items, dict):
                return detector
            for name, spec in items.items():
                if isinstance(spec, dict) and 'receipt' in spec:
                    detector.receipts[name] = PickupReceipt.load(path.parent, spec['receipt'])
        return detector


def load_profiles_from_json(json_path: str | Path) -> Dict[str, MaterialVisualProfile]:
    """从 configs/collectible_profiles.json 加载可配置采集物视觉特征（缺省合并内置默认集）。"""
    merged: Dict[str, MaterialVisualProfile] = dict(DEFAULT_MATERIAL_PROFILES)
    path = Path(json_path)
    if not path.is_file():
        return merged
    raw = json.loads(path.read_text(encoding='utf-8'))
    items = raw.get('profiles') if isinstance(raw, dict) else None
    if not isinstance(items, dict):
        return merged
    for mat_name, cfg in items.items():
        if not isinstance(cfg, dict):
            continue
        low = cfg.get('hsv_low')
        high = cfg.get('hsv_high')
        if not (isinstance(low, list) and len(low) == 3 and isinstance(high, list) and len(high) == 3):
            continue
        merged[str(mat_name)] = MaterialVisualProfile(
            material_type=str(mat_name),
            hsv_low=(int(low[0]), int(low[1]), int(low[2])),
            hsv_high=(int(high[0]), int(high[1]), int(high[2])),
            min_area_px=float(cfg.get('min_area_px', 24.0)),
            max_area_px=float(cfg.get('max_area_px', 6000.0)),
            min_v_peak=int(cfg.get('min_v_peak', 180)),
        )
    return merged


@dataclass(frozen=True)
class PickupEventSignal:
    """帧间拾取事件信号：当 3D 大世界 F 键交互提示出现后在确认窗口内消失时触发。"""

    triggered: bool
    material_type: Optional[str]
    confidence: float
    prompt_frames: int
    reason: str = ''


class PickupEventTracker:
    """跟踪连续帧的 3D 主画面拾取提示，输出高置信度拾取完成事件。"""

    def __init__(self, min_prompt_frames: int = 1, confirm_absent_frames: int = 1) -> None:
        self._min_prompt_frames = max(1, int(min_prompt_frames))
        self._confirm_absent_frames = max(1, int(confirm_absent_frames))
        self._active_prompt_frames: int = 0
        self._absent_after_prompt: int = 0
        self._last_material: Optional[str] = None
        self._peak_conf: float = 0.0

    def reset(self) -> None:
        self._active_prompt_frames = 0
        self._absent_after_prompt = 0
        self._last_material = None
        self._peak_conf = 0.0

    def update(
        self,
        det: CollectibleDetection,
        fallback_material: Optional[str] = None,
    ) -> PickupEventSignal:
        """输入当前帧检测结果；若检测到 F 提示出现后消失则返回 triggered=True。"""
        if det.prompt_visible:
            self._active_prompt_frames += 1
            self._absent_after_prompt = 0
            if det.material_type:
                self._last_material = det.material_type
            elif self._last_material is None and fallback_material:
                self._last_material = fallback_material
            self._peak_conf = max(self._peak_conf, float(det.confidence))
            return PickupEventSignal(
                triggered=False,
                material_type=self._last_material,
                confidence=self._peak_conf,
                prompt_frames=self._active_prompt_frames,
                reason='prompt_active',
            )

        if self._active_prompt_frames >= self._min_prompt_frames:
            self._absent_after_prompt += 1
            if self._absent_after_prompt >= self._confirm_absent_frames:
                mat = self._last_material or fallback_material
                conf = max(0.92, min(0.99, self._peak_conf))
                pf = self._active_prompt_frames
                self.reset()
                return PickupEventSignal(
                    triggered=True,
                    material_type=mat,
                    confidence=round(conf, 4),
                    prompt_frames=pf,
                    reason='prompt_disappeared_pickup_confirmed',
                )
            return PickupEventSignal(
                triggered=False,
                material_type=self._last_material,
                confidence=self._peak_conf,
                prompt_frames=self._active_prompt_frames,
                reason='awaiting_disappear_confirm',
            )

        # 未达到有效提示帧数就消失，重置
        self.reset()
        return PickupEventSignal(
            triggered=False,
            material_type=None,
            confidence=0.0,
            prompt_frames=0,
            reason='idle',
        )


@dataclass(frozen=True)
class ContactPickupSignal:
    """无 F 键提示的触碰吸收事件信号（适配「星光的追寻」等触碰光球直接收集机制）。"""

    triggered: bool
    material_type: Optional[str]
    confidence: float
    approach_frames: int
    min_player_dist_px: float
    reason: str = ''


class ContactPickupTracker:
    """追踪 3D 大世界星光光球向画面中心角色汇聚并在 1-3 帧内消失的触碰吸收事件。"""

    def __init__(
        self,
        player_anchor_norm: Tuple[float, float] = (480.0, 310.0),
        contact_zone_radius_px: float = 165.0,
        min_approach_frames: int = 1,
        confirm_absent_frames: int = 1,
    ) -> None:
        self._anchor = (float(player_anchor_norm[0]), float(player_anchor_norm[1]))
        self._zone_r = float(contact_zone_radius_px)
        self._min_approach_frames = max(1, int(min_approach_frames))
        self._confirm_absent_frames = max(1, int(confirm_absent_frames))
        self._approach_frames: int = 0
        self._absent_frames: int = 0
        self._min_dist: float = 9999.0
        self._last_material: Optional[str] = None
        self._peak_conf: float = 0.0

    def reset(self) -> None:
        self._approach_frames = 0
        self._absent_frames = 0
        self._min_dist = 9999.0
        self._last_material = None
        self._peak_conf = 0.0

    def update(
        self,
        det: CollectibleDetection,
        target_materials: Optional[set[str]] = None,
    ) -> ContactPickupSignal:
        """更新单帧检测结果；若目标在角色触碰区内收敛后消失则触发触碰吸收确认。"""
        in_zone = False
        dist = 9999.0
        if (
            det.detected
            and det.center_norm is not None
            and det.material_type is not None
            and (not target_materials or det.material_type in target_materials)
        ):
            dx = float(det.center_norm[0]) - self._anchor[0]
            dy = float(det.center_norm[1]) - self._anchor[1]
            dist = float((dx * dx + dy * dy) ** 0.5)
            in_zone = dist <= self._zone_r

        if in_zone:
            self._approach_frames += 1
            self._absent_frames = 0
            self._min_dist = min(self._min_dist, dist)
            self._last_material = det.material_type
            self._peak_conf = max(self._peak_conf, float(det.confidence))
            return ContactPickupSignal(
                triggered=False,
                material_type=self._last_material,
                confidence=self._peak_conf,
                approach_frames=self._approach_frames,
                min_player_dist_px=round(self._min_dist, 2),
                reason='orb_approaching_player',
            )

        if self._approach_frames >= self._min_approach_frames:
            self._absent_frames += 1
            if self._absent_frames >= self._confirm_absent_frames:
                mat = self._last_material
                conf = max(0.88, min(0.97, self._peak_conf))
                af = self._approach_frames
                md = self._min_dist
                self.reset()
                return ContactPickupSignal(
                    triggered=True,
                    material_type=mat,
                    confidence=round(conf, 4),
                    approach_frames=af,
                    min_player_dist_px=round(md, 2),
                    reason='orb_contact_absorbed',
                )
            return ContactPickupSignal(
                triggered=False,
                material_type=self._last_material,
                confidence=self._peak_conf,
                approach_frames=self._approach_frames,
                min_player_dist_px=round(self._min_dist, 2),
                reason='awaiting_absorb_confirm',
            )

        self.reset()
        return ContactPickupSignal(
            triggered=False,
            material_type=None,
            confidence=0.0,
            approach_frames=0,
            min_player_dist_px=9999.0,
            reason='idle',
        )
