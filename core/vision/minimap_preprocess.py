"""小地图自动裁剪与圆形去 UI 边框预处理（零 OK-script 依赖）。

实机校准基准（源自 tasks/dust_vision.py 在 1920x1080 实机截图 tests/images/world.png 的标定）：
  - 1920x1080 小地图裁剪框: x ∈ [74, 286], y ∈ [14, 226]（212×212，圆心 (180, 120)，半径 106）
  - 960x540 归一化坐标系:   center_norm = (90.0, 60.0)，radius_px = 53（106×106）
  所有几何与阈值参数均可通过 MinimapConfig 覆盖。
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Dict, Optional, Tuple, Union

import cv2
import numpy as np

from core.contracts import FramePacket, MinimapPatch, NORM_HEIGHT, NORM_WIDTH


@dataclass(frozen=True)
class MinimapConfig:
    """小地图裁剪与圆形去边掩膜配置（960x540 归一化坐标系）。"""

    center_norm: Tuple[float, float] = (90.0, 60.0)
    radius_px: int = 53
    outer_ring_ratio: float = 0.88      # 剔除外圈 UI 边框与指南针刻度（r > outer_ring_ratio * R）
    inner_core_ratio: float = 0.16      # 剔除中心玩家箭头区域（r < inner_core_ratio * R）
    suppress_ui_markers: bool = True    # 抑制环形区内高饱和度 UI 图标/任务黄点/青色箭头
    enable_center_refine: bool = False  # 可选：在 ±refine_range_px 内基于圆形梯度微调圆心
    refine_range_px: int = 2
    auto_detect_circle: bool = False    # 可选：在左上角小地图预期区自动检测圆心与半径（适配异形 HUD/视频）
    auto_detect_roi: Tuple[int, int, int, int] = (0, 0, 220, 180)
    auto_min_radius_px: int = 34
    auto_max_radius_px: int = 72
    dark_v_thresh: int = 18             # 黑屏/暗遮挡亮度阈值
    overexposed_v_thresh: int = 250     # 过曝白屏亮度阈值
    overexposed_s_max: int = 20
    low_contrast_std_thresh: float = 8.0
    occlusion_alert_ratio: float = 0.45
    require_current_circle: bool = False  # 实机不能仅靠上一帧圆心或默认裁剪框判定 HUD 存在


class MinimapPreprocessor:
    """从 960x540 游戏帧提取纯净小地图地形纹理与去 UI 边框二值掩膜。"""

    def __init__(self, config: Optional[MinimapConfig] = None) -> None:
        self.config = config or MinimapConfig()
        self._annular_cache: Dict[Tuple[int, float, float], np.ndarray] = {}
        self._cached_circle: Optional[Tuple[float, float, int]] = None

    def _get_annular_mask(self, radius: int, outer_ratio: float, inner_ratio: float) -> np.ndarray:
        key = (int(radius), round(float(outer_ratio), 4), round(float(inner_ratio), 4))
        cached = self._annular_cache.get(key)
        if cached is not None:
            return cached
        size = 2 * radius
        yy, xx = np.ogrid[:size, :size]
        cy = radius - 0.5
        cx = radius - 0.5
        dist2 = (xx - cx) ** 2 + (yy - cy) ** 2
        r_out2 = (radius * outer_ratio) ** 2
        r_in2 = (radius * inner_ratio) ** 2
        mask = np.zeros((size, size), dtype=np.uint8)
        mask[(dist2 <= r_out2) & (dist2 >= r_in2)] = 255
        self._annular_cache[key] = mask
        return mask

    @staticmethod
    def _extract_square_crop(norm_bgr: np.ndarray, cx: float, cy: float, radius: int) -> np.ndarray:
        """以 (cx, cy) 为中心安全裁剪 (2R, 2R, 3) 正方形区域，越界部分零填充。"""
        size = 2 * radius
        h, w = norm_bgr.shape[:2]
        x0 = int(round(cx)) - radius
        y0 = int(round(cy)) - radius
        x1 = x0 + size
        y1 = y0 + size

        if x0 >= 0 and y0 >= 0 and x1 <= w and y1 <= h:
            return np.ascontiguousarray(norm_bgr[y0:y1, x0:x1])

        out = np.zeros((size, size, 3), dtype=np.uint8)
        sx0, sy0 = max(0, x0), max(0, y0)
        sx1, sy1 = min(w, x1), min(h, y1)
        if sx1 > sx0 and sy1 > sy0:
            dx0, dy0 = sx0 - x0, sy0 - y0
            out[dy0:dy0 + (sy1 - sy0), dx0:dx0 + (sx1 - sx0)] = norm_bgr[sy0:sy1, sx0:sx1]
        return out

    def _refine_center(self, norm_bgr: np.ndarray, cfg: MinimapConfig) -> Tuple[float, float]:
        """在配置中心 ±refine_range_px 范围内寻找外环边缘响应最强点（兼容轻微分辨率偏移）。"""
        cx0, cy0 = cfg.center_norm
        r = cfg.radius_px
        rng = max(0, int(cfg.refine_range_px))
        if rng == 0:
            return cx0, cy0

        pad = rng + 2
        roi = self._extract_square_crop(norm_bgr, cx0, cy0, r + pad)
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 60, 150)

        best_score = -1.0
        best_dx, best_dy = 0, 0
        # 采样外圆周 36 个方向点评估环状边缘响应
        angles = np.linspace(0.0, 2.0 * np.pi, 36, endpoint=False)
        cos_a = np.cos(angles) * (r * 0.94)
        sin_a = np.sin(angles) * (r * 0.94)
        base = r + pad
        eh, ew = edges.shape
        for dy in range(-rng, rng + 1):
            for dx in range(-rng, rng + 1):
                xs = np.clip(np.round(base + dx + cos_a).astype(np.int32), 0, ew - 1)
                ys = np.clip(np.round(base + dy + sin_a).astype(np.int32), 0, eh - 1)
                score = float(edges[ys, xs].mean())
                if score > best_score:
                    best_score = score
                    best_dx, best_dy = dx, dy
        if best_score < 20.0:
            return cx0, cy0
        return cx0 + float(best_dx), cy0 + float(best_dy)

    def _detect_minimap_circle(
        self,
        norm_bgr: np.ndarray,
        cfg: MinimapConfig,
    ) -> Tuple[float, float, int]:
        """在左上角预期区域内通过圆环梯度/HoughCircles 自适应检测小地图圆心与半径。"""
        self._circle_visible = False
        h, w = norm_bgr.shape[:2]
        x0, y0, x1, y1 = cfg.auto_detect_roi
        rx0, ry0 = max(0, int(x0)), max(0, int(y0))
        rx1, ry1 = min(w, int(x1)), min(h, int(y1))
        if rx1 - rx0 < 40 or ry1 - ry0 < 40:
            return cfg.center_norm[0], cfg.center_norm[1], int(cfg.radius_px)

        gray = cv2.cvtColor(norm_bgr[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 1.2)
        circles = cv2.HoughCircles(
            blur,
            cv2.HOUGH_GRADIENT,
            dp=1.2,
            minDist=40,
            param1=100,
            param2=30,
            minRadius=int(cfg.auto_min_radius_px),
            maxRadius=int(cfg.auto_max_radius_px),
        )
        if circles is not None and len(circles[0]) > 0:
            candidates = circles[0]
            if cfg.require_current_circle:
                # 只接受左上角小地图附近的圆，菜单中的其它圆形图标不算。
                candidates = [c for c in candidates if abs(c[0] + rx0 - cfg.center_norm[0]) <= 14
                              and abs(c[1] + ry0 - cfg.center_norm[1]) <= 14
                              and abs(c[2] - cfg.radius_px) <= 9]
                if not candidates:
                    return cfg.center_norm[0], cfg.center_norm[1], int(cfg.radius_px)
            c = candidates[0]
            det_cx = float(c[0]) + rx0
            det_cy = float(c[1]) + ry0
            det_r = max(16, int(round(float(c[2]))))
            self._circle_visible = True
            if self._cached_circle is None:
                self._cached_circle = (det_cx, det_cy, det_r)
            else:
                prev_cx, prev_cy, prev_r = self._cached_circle
                if abs(det_cx - prev_cx) <= 18.0 and abs(det_cy - prev_cy) <= 18.0:
                    self._cached_circle = (
                        0.75 * prev_cx + 0.25 * det_cx,
                        0.75 * prev_cy + 0.25 * det_cy,
                        int(round(0.75 * prev_r + 0.25 * det_r)),
                    )
            return self._cached_circle

        if self._cached_circle is not None:
            return self._cached_circle
        return cfg.center_norm[0], cfg.center_norm[1], int(cfg.radius_px)

    def _build_ui_marker_mask(self, hsv: np.ndarray) -> np.ndarray:
        """检测小地图内的高饱和度 UI 标记（任务黄点、亮青色玩家图标、高饱和红/紫提示点）。"""
        cyan_arrow = cv2.inRange(hsv, (78, 30, 195), (108, 175, 255))
        yellow_quest = cv2.inRange(hsv, (16, 150, 205), (36, 255, 255))
        red_orange_pin = cv2.inRange(hsv, (0, 170, 200), (14, 255, 255))
        ui = cv2.bitwise_or(cyan_arrow, cv2.bitwise_or(yellow_quest, red_orange_pin))
        return ui

    def preprocess(
        self,
        frame: Union[FramePacket, np.ndarray],
        config: Optional[MinimapConfig] = None,
    ) -> MinimapPatch:
        """执行小地图裁剪、双环去边、UI 图标抑制与遮挡比例评估。"""
        t0 = time.perf_counter()
        cfg = config or self.config

        if isinstance(frame, FramePacket):
            norm_bgr = frame.norm_bgr
        else:
            arr = np.asarray(frame)
            if arr.ndim != 3 or arr.shape[2] != 3:
                raise ValueError(f'期望 3 通道 BGR 图像，实际 shape={arr.shape}')
            if arr.shape[0] == NORM_HEIGHT:
                norm_bgr = arr
            elif arr.shape[1] != NORM_WIDTH or arr.shape[0] != NORM_HEIGHT:
                norm_bgr = cv2.resize(arr, (NORM_WIDTH, NORM_HEIGHT), interpolation=cv2.INTER_AREA)
            else:
                norm_bgr = arr

        if cfg.auto_detect_circle:
            cx, cy, radius = self._detect_minimap_circle(norm_bgr, cfg)
        else:
            cx, cy = self._refine_center(norm_bgr, cfg) if cfg.enable_center_refine else cfg.center_norm
            radius = max(8, int(cfg.radius_px))
        crop_bgr = self._extract_square_crop(norm_bgr, cx, cy, radius)
        crop_gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)

        annular_mask = self._get_annular_mask(radius, cfg.outer_ring_ratio, cfg.inner_core_ratio)
        annular_bool = annular_mask > 0
        total_annular = int(np.count_nonzero(annular_bool))

        terrain_mask = annular_mask.copy()
        ui_marker_mask = np.zeros_like(annular_mask)
        if cfg.suppress_ui_markers:
            ui_marker_mask = self._build_ui_marker_mask(hsv)
            terrain_mask[ui_marker_mask > 0] = 0

        # 遮挡检测：黑屏/极暗像素、过曝白屏像素、UI 覆盖与低对比度平板画面
        v_chan = hsv[:, :, 2]
        s_chan = hsv[:, :, 1]
        dark_mask = v_chan < cfg.dark_v_thresh
        overexp_mask = (v_chan > cfg.overexposed_v_thresh) & (s_chan < cfg.overexposed_s_max)
        occluded_pixels = annular_bool & (dark_mask | overexp_mask | (ui_marker_mask > 0))
        pixel_occ_ratio = float(np.count_nonzero(occluded_pixels)) / max(1, total_annular)

        ring_std = float(crop_gray[annular_bool].std()) if total_annular > 0 else 0.0
        if ring_std < cfg.low_contrast_std_thresh:
            flat_penalty = 1.0 - (ring_std / max(1e-6, cfg.low_contrast_std_thresh))
            ui_occluded_ratio = max(pixel_occ_ratio, min(1.0, 0.65 + 0.35 * flat_penalty))
        else:
            ui_occluded_ratio = pixel_occ_ratio

        ui_occluded_ratio = round(max(0.0, min(1.0, ui_occluded_ratio)), 4)
        if cfg.require_current_circle and cfg.auto_detect_circle and not self._circle_visible:
            ui_occluded_ratio = 1.0
            self._cached_circle = None
        is_occluded = ui_occluded_ratio >= cfg.occlusion_alert_ratio

        # 遮挡严重时将掩膜置零，避免上游把黑屏/弹窗当作有效地形特征
        if is_occluded:
            terrain_mask[:] = 0

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return MinimapPatch(
            center_norm=(float(cx), float(cy)),
            radius_px=radius,
            crop_bgr=crop_bgr,
            crop_gray=crop_gray,
            terrain_mask=terrain_mask,
            ui_occluded_ratio=ui_occluded_ratio,
            is_occluded=is_occluded,
            preprocess_ms=elapsed_ms,
        )
