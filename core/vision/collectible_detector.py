"""采集物与拾取交互提示视觉检测器（纯 OpenCV + NumPy，零 OK-script 依赖）。

所有内部检测均统一在 960×540 归一化坐标系下执行：
  - 支持多材料 HSV + 形态学 + 轮廓几何特征 Profile 注册与扩展；
  - 支持屏幕中右拾取交互提示（F 键高亮徽标/提示框）局部 ROI 检测；
  - 对全黑、全白过曝或大地图遮挡等异常画面自动安全返回空结果，防止误报。
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from core.contracts import NORM_HEIGHT, NORM_WIDTH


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


class CollectibleDetector:
    """960×540 归一化采集物与 F 键拾取提示视觉检测器。"""

    def __init__(
        self,
        config: Optional[CollectibleDetectorConfig] = None,
        profiles: Optional[Dict[str, MaterialVisualProfile]] = None,
    ) -> None:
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

    def _detect_interact_prompt(self, hsv: np.ndarray) -> Tuple[bool, float]:
        """检测屏幕中右侧 F 键拾取交互提示框（深色半透底 + 高亮白/金色键帽徽标）。"""
        x0, y0, x1, y1 = self._config.prompt_roi_norm
        roi = hsv[y0:y1, x0:x1]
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
    ) -> Tuple[bool, Optional[str], float, Optional[Tuple[float, float]], Optional[Tuple[float, float, float, float]]]:
        x0, y0, x1, y1 = self._config.search_roi_norm
        roi = hsv[y0:y1, x0:x1]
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
                v_score = min(1.0, (v_peak - prof.min_v_peak + 40.0) / 115.0)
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
    ) -> CollectibleDetection:
        """检测单帧画面中的目标采集物与 F 键交互提示。"""
        t0 = time.perf_counter()
        norm_bgr = self._normalize_frame(frame_bgr)
        hsv = cv2.cvtColor(norm_bgr, cv2.COLOR_BGR2HSV)

        abnormal, ab_reason = self._is_abnormal_screen(hsv)
        if abnormal:
            return CollectibleDetection(
                detected=False,
                material_type=None,
                prompt_visible=False,
                confidence=0.0,
                processing_ms=(time.perf_counter() - t0) * 1000.0,
                reason=ab_reason,
            )

        prompt_vis, prompt_score = self._detect_interact_prompt(hsv)

        if target_material is not None and target_material in self._profiles:
            profiles = [self._profiles[target_material]]
        else:
            profiles = list(self._profiles.values())

        mat_found, mat_type, mat_conf, center, bbox = self._detect_material_in_roi(hsv, profiles)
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
