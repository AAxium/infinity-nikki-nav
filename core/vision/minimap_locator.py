"""两阶段连续帧小地图位置估计器（局部 ROI 掩膜模板跟踪 + ORB/AKAZE 全局重同步 + 2D 状态滤波）。

设计原则（严格遵守零 OK-script 依赖与物理一致性）：
  - 阶段 A（Tracking）：利用上一帧滤波位置与速度预测 (pred_x, pred_y)，在有限搜索窗内使用
    cv2.matchTemplate(TM_CCOEFF_NORMED, mask=terrain_mask) + 3×3 亚像素抛物线拟合，
    典型单帧耗时 1~4 ms，常规跑图期间无需打开大地图。
  - 阶段 B（Re-sync）：仅在冷启动（无历史位置）或 Tracking 连续失锁时触发，使用掩膜约束的
    ORB/AKAZE 特征匹配 + RANSAC 2×3 仿射估计 + 局部模板二次确认（必要时辅以 0.5x 粗搜索）。
  - 物理门控与 2D 状态滤波：结合 MinimapMotionEstimator 帧间位移一致性校验与最大步长上限，
    拦截遮挡与远距离跳变飞点，并通过自适应 α-β 常速滤波器平滑输出 WorldCoord 与速度估计。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import time
from typing import Any, Optional, Tuple, Union

import cv2
import numpy as np

from core.contracts import (
    ConfidenceLevel,
    HeadingEstimate,
    MinimapPatch,
    PoseEstimate,
    WorldCoord,
)
from core.vision.camera_motion import (
    AffineMotionConfig,
    AffineMotionResult,
    MinimapMotionEstimator,
    decompose_partial_affine,
)


@dataclass(frozen=True)
class MapCoordinateTransform:
    """区域底图像素坐标与 WorldCoord 双向换算（默认沿用 map_frame.py 星海原点 (537, 373)）。"""

    region_id: str = 'star_sea'
    origin_px: Tuple[float, float] = (537.0, 373.0)
    world_per_px: float = 1.0
    layer: int = 0
    world_per_px_y: Optional[float] = None

    @property
    def scale_x(self) -> float:
        return float(self.world_per_px)

    @property
    def scale_y(self) -> float:
        return float(self.world_per_px if self.world_per_px_y is None else self.world_per_px_y)

    def pixel_to_world(self, px: float, py: float) -> WorldCoord:
        wx = (float(px) - self.origin_px[0]) * self.scale_x
        wy = (float(py) - self.origin_px[1]) * self.scale_y
        return WorldCoord(
            region_id=self.region_id,
            x=round(wx, 3),
            y=round(wy, 3),
            layer=self.layer,
            coord_space='region_map',
        )

    def world_to_pixel(self, coord: WorldCoord) -> Tuple[float, float]:
        sx = self.scale_x
        sy = self.scale_y
        inv_x = 1.0 / (sx if abs(sx) > 1e-9 else 1e-9)
        inv_y = 1.0 / (sy if abs(sy) > 1e-9 else 1e-9)
        px = float(coord.x) * inv_x + self.origin_px[0]
        py = float(coord.y) * inv_y + self.origin_px[1]
        return px, py

    @classmethod
    def from_region(cls, region: Any, layer: int = 0) -> 'MapCoordinateTransform':
        """由 RegionDescriptor（及其 CoordinateTransform）精确派生 MapCoordinateTransform。"""
        tf = region.transform
        M = tf.m_px_to_world
        ox, oy = tf.world_to_pixel(WorldCoord(region_id=str(region.region_id), x=0.0, y=0.0))
        sx = float(M[0, 0])
        sy = float(M[1, 1])
        return cls(
            region_id=str(region.region_id),
            origin_px=(float(ox), float(oy)),
            world_per_px=sx,
            layer=int(layer),
            world_per_px_y=None if abs(sy - sx) <= 1e-12 else sy,
        )


@dataclass(frozen=True)
class LocatorConfig:
    """MinimapLocator 两阶段定位与滤波配置。"""

    search_radius_px: int = 24            # Tracking 模式局部 ROI 搜索半径
    tracking_min_score: float = 0.55      # Tracking 接受阈值
    high_conf_score: float = 0.72         # HIGH 置信度阈值
    resync_min_inliers: int = 8
    resync_min_inlier_ratio: float = 0.25
    resync_min_verify_score: float = 0.55
    resync_max_rotation_deg: float = 10.0
    resync_coarse_scale: float = 0.5      # 特征稀疏时的 0.5x 粗搜兜底尺度
    multiscale_enabled: bool = False      # 可选：全局重同步时启用多尺度模板匹配（适配不同小地图缩放倍率）
    multiscale_factors: Tuple[float, ...] = (0.55, 0.70, 0.85, 1.0, 1.15, 1.35)
    min_multiscale_tpl_px: int = 24       # 防止极小模板退化误匹配
    resync_cooldown_frames: int = 3       # 防止异常期连续每帧触发重同步
    max_speed_px_per_sec: float = 120.0   # 物理最大移速（底图像素/秒）
    max_step_px: float = 22.0             # 单帧物理最大合理位移步长
    motion_residual_max_px: float = 6.5   # 模板位移与仿射光流位移最大允许残差
    motion_override_score: float = 0.90   # 极高模板相关度时可放宽轻度光流误差
    filter_alpha: float = 0.68            # 2D α-β 滤波器位置增益
    filter_beta: float = 0.22             # 2D α-β 滤波器速度增益
    max_consecutive_misses: int = 3       # 连续失锁超过此数后自动切入 Re-sync
    feature_detector: str = 'orb'         # 'orb' | 'akaze'
    orb_map_features: int = 2500
    orb_patch_features: int = 300
    lowe_ratio: float = 0.78


class _StateFilter2D:
    """轻量 2D 常速 α-β 状态滤波器（支持 Re-sync 无拖尾重置）。"""

    def __init__(self, alpha: float = 0.68, beta: float = 0.22) -> None:
        self.alpha = float(alpha)
        self.beta = float(beta)
        self.x: Optional[float] = None
        self.y: Optional[float] = None
        self.vx: float = 0.0
        self.vy: float = 0.0
        self.ts: Optional[float] = None

    @property
    def initialized(self) -> bool:
        return self.x is not None and self.y is not None

    def reset(self, x: Optional[float] = None, y: Optional[float] = None, ts: Optional[float] = None) -> None:
        self.x = float(x) if x is not None else None
        self.y = float(y) if y is not None else None
        self.vx = 0.0
        self.vy = 0.0
        self.ts = float(ts) if ts is not None else None

    def predict(self, ts: float, max_dt: float = 1.0) -> Optional[Tuple[float, float]]:
        if not self.initialized:
            return None
        dt = max(0.0, min(max_dt, float(ts) - (self.ts if self.ts is not None else float(ts))))
        return float(self.x + self.vx * dt), float(self.y + self.vy * dt)

    def update(self, meas_x: float, meas_y: float, ts: float) -> Tuple[float, float, Tuple[float, float]]:
        if not self.initialized or self.ts is None:
            self.reset(meas_x, meas_y, ts)
            return float(meas_x), float(meas_y), (0.0, 0.0)
        dt = max(1e-3, min(1.0, float(ts) - self.ts))
        pred_x = self.x + self.vx * dt
        pred_y = self.y + self.vy * dt
        rx = float(meas_x) - pred_x
        ry = float(meas_y) - pred_y
        self.x = pred_x + self.alpha * rx
        self.y = pred_y + self.alpha * ry
        self.vx = self.vx + (self.beta / dt) * rx
        self.vy = self.vy + (self.beta / dt) * ry
        self.ts = float(ts)
        return float(self.x), float(self.y), (round(self.vx, 3), round(self.vy, 3))


def _subpixel_peak(res: np.ndarray, peak_x: int, peak_y: int) -> Tuple[float, float]:
    """3×3 抛物线亚像素峰值细化（边界处安全回退整像素）。"""
    h, w = res.shape
    dx = 0.0
    dy = 0.0
    if 0 < peak_x < w - 1:
        left = float(res[peak_y, peak_x - 1])
        mid = float(res[peak_y, peak_x])
        right = float(res[peak_y, peak_x + 1])
        denom = left - 2.0 * mid + right
        if abs(denom) > 1e-6 and denom < 0.0:
            dx = max(-0.5, min(0.5, 0.5 * (left - right) / denom))
    if 0 < peak_y < h - 1:
        up = float(res[peak_y - 1, peak_x])
        mid = float(res[peak_y, peak_x])
        down = float(res[peak_y + 1, peak_x])
        denom = up - 2.0 * mid + down
        if abs(denom) > 1e-6 and denom < 0.0:
            dy = max(-0.5, min(0.5, 0.5 * (up - down) / denom))
    return float(peak_x) + dx, float(peak_y) + dy


class MinimapLocator:
    """连续帧小地图定位器（Tracking 局部模板匹配 + 失锁全局 Re-sync + 仿射门控 + 2D 滤波）。"""

    def __init__(
        self,
        region_map: Union[np.ndarray, str, Path],
        transform: Optional[MapCoordinateTransform] = None,
        config: Optional[LocatorConfig] = None,
        motion_estimator: Optional[MinimapMotionEstimator] = None,
    ) -> None:
        if isinstance(region_map, (str, Path)):
            map_path = Path(region_map)
            img = None
            if map_path.is_file() and map_path.stat().st_size > 0:
                try:
                    buf = np.fromfile(str(map_path), dtype=np.uint8)
                    if buf.size > 0:
                        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
                except (OSError, cv2.error):
                    img = None
            if img is None:
                raise FileNotFoundError(f'无法读取区域底图: {region_map}')
            self.map_bgr = img
        else:
            arr = np.asarray(region_map)
            if arr.ndim == 2:
                self.map_bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
            elif arr.ndim == 3 and arr.shape[2] == 3:
                self.map_bgr = np.ascontiguousarray(arr)
            else:
                raise ValueError(f'区域底图维度无效: {arr.shape}')

        self.map_gray: np.ndarray = cv2.cvtColor(self.map_bgr, cv2.COLOR_BGR2GRAY)
        self.map_h, self.map_w = self.map_gray.shape[:2]
        self.transform = transform or MapCoordinateTransform()
        self.config = config or LocatorConfig()
        self.motion_estimator = motion_estimator or MinimapMotionEstimator(AffineMotionConfig())
        self._filter = _StateFilter2D(alpha=self.config.filter_alpha, beta=self.config.filter_beta)

        # 延迟缓存底图全局特征（仅在冷启动/失锁 Re-sync 时使用）
        self._map_kp = None
        self._map_desc = None
        self._map_coarse: Optional[np.ndarray] = None
        self._coarse_peak_cache = None

        self._prev_patch: Optional[MinimapPatch] = None
        self._locked_scale: float = 1.0
        self._consecutive_misses: int = 0
        self._frames_since_resync: int = 999
        self._total_frames: int = 0
        self._tracking_frames: int = 0
        self._resync_frames: int = 0
        self._last_locate_ran_global_resync: bool = False

    def reset(self) -> None:
        """清空全部跟踪与滤波状态（跨区域或重开任务时调用）。"""
        self._filter.reset()
        self._prev_patch = None
        self._coarse_peak_cache = None
        self._locked_scale = 1.0
        self._consecutive_misses = 0
        self._frames_since_resync = 999
        self._last_locate_ran_global_resync = False

    def set_prior_pixel(self, px: float, py: float, timestamp_monotonic: float = 0.0) -> None:
        """手动注入已知像素先验（例如刚完成传送点锚定后调用）。"""
        self._filter.reset(px, py, timestamp_monotonic)
        self._consecutive_misses = 0

    @property
    def locked_scale(self) -> float:
        """当前多尺度跟踪锁定的模板缩放倍率（1.0 表示原比例）。"""
        return float(self._locked_scale)

    @property
    def last_locate_ran_global_resync(self) -> bool:
        """最近一次 locate() 调用是否已执行过全局 _global_resync()。"""
        return bool(self._last_locate_ran_global_resync)

    @property
    def stats(self) -> dict:
        return {
            'total_frames': self._total_frames,
            'tracking_frames': self._tracking_frames,
            'resync_frames': self._resync_frames,
            'tracking_ratio': round(self._tracking_frames / max(1, self._total_frames), 4),
        }

    # ---------------- 阶段 A：局部 ROI 掩膜模板匹配 ----------------

    def _local_template_match(
        self,
        patch: MinimapPatch,
        center_x: float,
        center_y: float,
        search_radius: int,
        scale: Optional[float] = None,
    ) -> Tuple[Optional[float], Optional[float], float]:
        """在 (center_x, center_y) 周围 search_radius 像素内执行掩膜模板匹配（支持锁定多尺度跟踪）。"""
        sc = float(self._locked_scale if scale is None else scale)
        if abs(sc - 1.0) > 1e-3:
            tw_s = int(round(patch.crop_gray.shape[1] * sc))
            th_s = int(round(patch.crop_gray.shape[0] * sc))
            if tw_s < self.config.min_multiscale_tpl_px or th_s < self.config.min_multiscale_tpl_px:
                return None, None, 0.0
            tpl = cv2.resize(patch.crop_gray, (tw_s, th_s), interpolation=cv2.INTER_AREA)
            mask = cv2.resize(patch.terrain_mask, (tw_s, th_s), interpolation=cv2.INTER_NEAREST)
        else:
            tpl = patch.crop_gray
            mask = patch.terrain_mask
        th, tw = tpl.shape[:2]
        half_w = tw / 2.0
        half_h = th / 2.0

        # ROI 覆盖以 (center_x, center_y) 为中心、半径 (half + search_radius) 的底图区域
        cx_i = int(round(center_x))
        cy_i = int(round(center_y))
        x0 = max(0, cx_i - (tw // 2) - search_radius)
        y0 = max(0, cy_i - (th // 2) - search_radius)
        x1 = min(self.map_w, cx_i + (tw - tw // 2) + search_radius)
        y1 = min(self.map_h, cy_i + (th - th // 2) + search_radius)

        if (x1 - x0) < tw or (y1 - y0) < th:
            return None, None, 0.0

        roi = self.map_gray[y0:y1, x0:x1]
        try:
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED, mask=mask)
        except cv2.error:
            return None, None, 0.0

        res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
        _min_v, max_v, _min_loc, max_loc = cv2.minMaxLoc(res)
        if not np.isfinite(max_v) or max_v <= 0.0:
            return None, None, 0.0

        sub_x, sub_y = _subpixel_peak(res, int(max_loc[0]), int(max_loc[1]))
        matched_cx = float(x0) + sub_x + half_w - 0.5
        matched_cy = float(y0) + sub_y + half_h - 0.5
        return matched_cx, matched_cy, float(max_v)

    # ---------------- 阶段 B：全局特征重同步（ORB / AKAZE + 粗搜兜底） ----------------

    def _build_detector(self, n_features: int):
        if self.config.feature_detector.lower() == 'akaze':
            return cv2.AKAZE_create()
        return cv2.ORB_create(nfeatures=n_features, fastThreshold=10)

    def _ensure_map_features(self) -> None:
        if self._map_kp is not None and self._map_desc is not None:
            return
        det = self._build_detector(self.config.orb_map_features)
        self._map_kp, self._map_desc = det.detectAndCompute(self.map_gray, None)

    def _coarse_peak(self, template: np.ndarray, mask: np.ndarray) -> tuple[float, tuple[int, int]]:
        """同一底图只保留上次粗搜索的峰值。精配准仍使用当前帧的全分辨率画面。"""
        key = (template.shape, template.dtype, template.tobytes(), mask.shape, mask.dtype, mask.tobytes())
        cached = self._coarse_peak_cache
        if cached is not None and cached[0] is self._map_coarse and cached[1] == key:
            return cached[2]
        scores = cv2.matchTemplate(self._map_coarse, template, cv2.TM_CCOEFF_NORMED, mask=mask)
        np.nan_to_num(scores, copy=False, nan=-1.0, posinf=-1.0, neginf=-1.0)
        _, peak, _, position = cv2.minMaxLoc(scores)
        self._coarse_peak_cache = self._map_coarse, key, (peak, position)
        return peak, position

    def _global_resync(
        self,
        patch: MinimapPatch,
    ) -> Tuple[Optional[float], Optional[float], float, float]:
        """在整张区域底图上重同步位置，返回 (px, py, verify_score, inlier_ratio)。"""
        cfg = self.config
        self._ensure_map_features()
        best_x: Optional[float] = None
        best_y: Optional[float] = None
        best_score: float = 0.0
        inlier_ratio: float = 0.0

        # B1. 掩膜约束 ORB / AKAZE 特征匹配 + RANSAC 2×3 仿射估计
        if self._map_desc is not None and len(self._map_kp) >= cfg.resync_min_inliers:
            det = self._build_detector(cfg.orb_patch_features)
            kp_p, desc_p = det.detectAndCompute(patch.crop_gray, patch.terrain_mask)
            if desc_p is not None and len(kp_p) >= cfg.resync_min_inliers:
                matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
                raw_matches = matcher.knnMatch(desc_p, self._map_desc, k=2)
                good = []
                for pair in raw_matches:
                    if len(pair) == 2 and pair[0].distance < cfg.lowe_ratio * pair[1].distance:
                        good.append(pair[0])
                if len(good) >= cfg.resync_min_inliers:
                    src = np.float32([kp_p[m.queryIdx].pt for m in good])
                    dst = np.float32([self._map_kp[m.trainIdx].pt for m in good])
                    M, inliers = cv2.estimateAffinePartial2D(
                        src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.5
                    )
                    if M is not None and inliers is not None:
                        n_in = int(np.count_nonzero(inliers))
                        ir = float(n_in) / max(1, len(good))
                        aff_scale, aff_rot_deg = decompose_partial_affine(M)
                        if cfg.multiscale_enabled and cfg.multiscale_factors:
                            min_s = max(0.10, float(min(cfg.multiscale_factors)) * 0.75)
                            max_s = float(max(cfg.multiscale_factors)) * 1.25
                        else:
                            min_s, max_s = 0.85, 1.15
                        scale_ok = min_s <= aff_scale <= max_s
                        rot_ok = abs(aff_rot_deg) <= float(cfg.resync_max_rotation_deg)
                        if (
                            n_in >= cfg.resync_min_inliers
                            and ir >= cfg.resync_min_inlier_ratio
                            and scale_ok
                            and rot_ok
                        ):
                            r = patch.radius_px
                            c = np.array([r - 0.5, r - 0.5, 1.0], dtype=np.float64)
                            mapped = M @ c
                            verify_scale = 1.0 if abs(aff_scale - 1.0) <= 0.04 else float(aff_scale)
                            vx, vy, vscore = self._local_template_match(
                                patch,
                                float(mapped[0]),
                                float(mapped[1]),
                                search_radius=8,
                                scale=verify_scale,
                            )
                            if vx is not None and vscore >= cfg.resync_min_verify_score:
                                best_x, best_y, best_score, inlier_ratio = vx, vy, vscore, ir
                                self._locked_scale = verify_scale

        # B2. 特征稀疏时的 0.5x 粗搜索 + 全分辨率精配准兜底
        if best_x is None:
            sc = cfg.resync_coarse_scale
            if self._map_coarse is None:
                cw = max(16, int(round(self.map_w * sc)))
                ch = max(16, int(round(self.map_h * sc)))
                self._map_coarse = cv2.resize(self.map_gray, (cw, ch), interpolation=cv2.INTER_AREA)
            tw_c = max(8, int(round(patch.crop_gray.shape[1] * sc)))
            th_c = max(8, int(round(patch.crop_gray.shape[0] * sc)))
            if self._map_coarse.shape[1] >= tw_c and self._map_coarse.shape[0] >= th_c:
                tpl_c = cv2.resize(patch.crop_gray, (tw_c, th_c), interpolation=cv2.INTER_AREA)
                msk_c = cv2.resize(patch.terrain_mask, (tw_c, th_c), interpolation=cv2.INTER_NEAREST)
                try:
                    max_v, max_loc = self._coarse_peak(tpl_c, msk_c)
                    if np.isfinite(max_v) and max_v >= 0.40:
                        cand_x = (float(max_loc[0]) + tw_c / 2.0) / sc
                        cand_y = (float(max_loc[1]) + th_c / 2.0) / sc
                        vx, vy, vscore = self._local_template_match(
                            patch, cand_x, cand_y, search_radius=12, scale=1.0
                        )
                        if vx is not None and vscore >= cfg.resync_min_verify_score:
                            best_x, best_y, best_score = vx, vy, vscore
                            self._locked_scale = 1.0
                except cv2.error:
                    pass

        # B3. 可选多尺度模板匹配兜底：0.5× 粗金字塔初筛 Top-2 峰值 + 全分辨率掩膜局部精配准
        # 当 B1/B2 未命中或仅得到低于 high_conf_score 的弱命中时，允许 B3 多尺度择优覆盖
        if cfg.multiscale_enabled and (best_x is None or best_score < cfg.high_conf_score):
            ms_best_v = -1.0
            ms_best_xy: Optional[Tuple[float, float]] = None
            ms_best_scale: float = 1.0
            ph, pw = patch.crop_gray.shape[:2]
            sc = max(0.25, min(0.75, float(cfg.resync_coarse_scale)))
            if self._map_coarse is None:
                cw = max(16, int(round(self.map_w * sc)))
                ch = max(16, int(round(self.map_h * sc)))
                self._map_coarse = cv2.resize(self.map_gray, (cw, ch), interpolation=cv2.INTER_AREA)

            # 取内接地形方框并将非地形像素（玩家箭头/UI/圆角）填充为地形均值，使粗扫 FFT 忽略干扰
            margin = int(round(min(pw, ph) * 0.16))
            if (pw - 2 * margin) >= 16 and (ph - 2 * margin) >= 16:
                clean_gray = patch.crop_gray[margin:ph - margin, margin:pw - margin].copy()
                clean_mask = patch.terrain_mask[margin:ph - margin, margin:pw - margin]
            else:
                clean_gray = patch.crop_gray.copy()
                clean_mask = patch.terrain_mask
            valid_px = clean_mask > 0
            if np.any(valid_px):
                clean_gray[~valid_px] = int(round(float(clean_gray[valid_px].mean())))
            ih, iw = clean_gray.shape[:2]

            for factor in cfg.multiscale_factors:
                f = float(factor)
                tw = int(round(pw * f))
                th = int(round(ph * f))
                if tw < cfg.min_multiscale_tpl_px or th < cfg.min_multiscale_tpl_px:
                    continue
                if tw >= self.map_w - 2 or th >= self.map_h - 2:
                    continue

                ctw = int(round(iw * f * sc))
                cth = int(round(ih * f * sc))
                use_coarse = (
                    ctw >= 12
                    and cth >= 12
                    and ctw < self._map_coarse.shape[1] - 2
                    and cth < self._map_coarse.shape[0] - 2
                )
                if use_coarse:
                    search_img = self._map_coarse
                    t_w, t_h, s_eff = ctw, cth, sc
                else:
                    ftw = max(10, int(round(iw * f)))
                    fth = max(10, int(round(ih * f)))
                    if ftw >= self.map_w - 2 or fth >= self.map_h - 2:
                        continue
                    search_img = self.map_gray
                    t_w, t_h, s_eff = ftw, fth, 1.0

                try:
                    tpl_s = cv2.resize(clean_gray, (t_w, t_h), interpolation=cv2.INTER_AREA)
                    res_s = cv2.matchTemplate(search_img, tpl_s, cv2.TM_CCOEFF_NORMED)
                    res_s = np.nan_to_num(res_s, nan=-1.0, posinf=-1.0, neginf=-1.0)
                except cv2.error:
                    continue

                work = res_s.copy()
                supp_r = max(6, t_w // 2)
                n_peaks = 4 if t_w <= 18 else 2
                for _ in range(n_peaks):
                    _mv, max_v, _ml, max_loc = cv2.minMaxLoc(work)
                    if not np.isfinite(max_v) or float(max_v) < 0.25:
                        break
                    cand_x = (float(max_loc[0]) + t_w / 2.0) / s_eff
                    cand_y = (float(max_loc[1]) + t_h / 2.0) / s_eff
                    vx, vy, vscore = self._local_template_match(
                        patch, cand_x, cand_y, search_radius=12, scale=f
                    )
                    if vx is not None and vscore > ms_best_v:
                        ms_best_v = float(vscore)
                        ms_best_xy = (float(vx), float(vy))
                        ms_best_scale = f
                    px0 = max(0, int(max_loc[0]) - supp_r)
                    py0 = max(0, int(max_loc[1]) - supp_r)
                    px1 = min(work.shape[1], int(max_loc[0]) + supp_r + 1)
                    py1 = min(work.shape[0], int(max_loc[1]) + supp_r + 1)
                    work[py0:py1, px0:px1] = -2.0

            if ms_best_xy is not None and ms_best_v >= cfg.resync_min_verify_score and ms_best_v > best_score:
                best_x, best_y, best_score = ms_best_xy[0], ms_best_xy[1], ms_best_v
                self._locked_scale = ms_best_scale

        return best_x, best_y, best_score, inlier_ratio

    # ---------------- 主定位入口 ----------------

    def locate(
        self,
        patch: MinimapPatch,
        heading: Optional[HeadingEstimate] = None,
        timestamp_monotonic: Optional[float] = None,
    ) -> PoseEstimate:
        """融合小地图预处理块与可选朝向估计，输出平滑后的 PoseEstimate。"""
        t0 = time.perf_counter()
        ts = float(timestamp_monotonic) if timestamp_monotonic is not None else time.monotonic()
        heading_deg = heading.heading_deg if heading is not None else None
        cfg = self.config
        self._total_frames += 1
        self._frames_since_resync += 1
        self._last_locate_ran_global_resync = False

        # 1. 遮挡拦截：直接拒绝更新滤波器，防止飞点
        if patch.is_occluded or int(cv2.countNonZero(patch.terrain_mask)) < 64:
            self._consecutive_misses += 1
            elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
            return PoseEstimate(
                coord=None,
                heading_deg=heading_deg,
                confidence_level=ConfidenceLevel.LOST,
                score=0.0,
                motion_consistent=False,
                source='minimap_locator',
                timestamp_monotonic=ts,
                reason='minimap_occluded',
                raw_match_score=0.0,
                affine_inlier_ratio=0.0,
                tracking_mode='occluded',
                velocity_px_s=(round(self._filter.vx, 3), round(self._filter.vy, 3)),
                locate_ms=elapsed,
            )

        # 2. 仅在具备阶段 A 局部跟踪资格时计算帧间小地图仿射光流（跳过冷启动与强制重同步的无效开销）
        stage_a_eligible = (
            self._filter.initialized
            and self._consecutive_misses < cfg.max_consecutive_misses
        )
        motion = AffineMotionResult(ok=False, degraded=True, reason='no_prev_frame')
        if stage_a_eligible and self._prev_patch is not None and not self._prev_patch.is_occluded:
            motion = self.motion_estimator.estimate(
                self._prev_patch.crop_gray,
                patch.crop_gray,
                self._prev_patch.terrain_mask,
                patch.terrain_mask,
            )

        # 3. 阶段 A：若存在有效滤波状态且未连续失锁超限，优先执行局部 ROI Tracking
        if stage_a_eligible:
            pred = self._filter.predict(ts)
            assert pred is not None
            pred_x, pred_y = pred
            mx, my, mscore = self._local_template_match(patch, pred_x, pred_y, cfg.search_radius_px)

            if mx is not None and mscore >= cfg.tracking_min_score:
                dt = max(1e-3, min(1.0, ts - (self._filter.ts if self._filter.ts is not None else ts)))
                obs_dx = mx - float(self._filter.x)
                obs_dy = my - float(self._filter.y)
                step_dist = math.hypot(obs_dx, obs_dy)
                max_allowed_step = max(cfg.max_step_px, cfg.max_speed_px_per_sec * dt + 6.0)

                inv_scale = 1.0 / max(0.10, float(self._locked_scale))
                motion_ok, motion_res = self.motion_estimator.check_displacement_consistency(
                    obs_dx * inv_scale, obs_dy * inv_scale, motion, max_residual_px=cfg.motion_residual_max_px
                )
                step_ok = step_dist <= max_allowed_step

                # 若出现超步长或与仿射运动严重矛盾（且非极高匹配分），拦截为异常跳变
                if step_ok and (motion_ok or mscore >= cfg.motion_override_score):
                    fx, fy, vel = self._filter.update(mx, my, ts)
                    self._prev_patch = patch
                    self._consecutive_misses = 0
                    self._tracking_frames += 1
                    conf_level = (
                        ConfidenceLevel.HIGH
                        if (mscore >= cfg.high_conf_score and motion_ok)
                        else ConfidenceLevel.MEDIUM
                    )
                    elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
                    return PoseEstimate(
                        coord=self.transform.pixel_to_world(fx, fy),
                        heading_deg=heading_deg,
                        confidence_level=conf_level,
                        score=round(mscore, 4),
                        motion_consistent=motion_ok,
                        source='minimap_tracking',
                        timestamp_monotonic=ts,
                        reason='ok',
                        raw_match_score=round(mscore, 4),
                        affine_inlier_ratio=motion.inlier_ratio,
                        tracking_mode='tracking',
                        velocity_px_s=vel,
                        locate_ms=elapsed,
                    )

                # 门控拦截：拒绝更新滤波状态，保持原轨迹不飞点
                self._consecutive_misses += 1
                elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
                reject_reason = (
                    f'step_gate_rejected:{step_dist:.1f}px'
                    if not step_ok
                    else f'motion_gate_rejected:{motion_res:.1f}px'
                )
                return PoseEstimate(
                    coord=self.transform.pixel_to_world(float(self._filter.x), float(self._filter.y)),
                    heading_deg=heading_deg,
                    confidence_level=ConfidenceLevel.LOW,
                    score=round(mscore, 4),
                    motion_consistent=False,
                    source='minimap_tracking',
                    timestamp_monotonic=ts,
                    reason=reject_reason,
                    raw_match_score=round(mscore, 4),
                    affine_inlier_ratio=motion.inlier_ratio,
                    tracking_mode='rejected',
                    velocity_px_s=(round(self._filter.vx, 3), round(self._filter.vy, 3)),
                    locate_ms=elapsed,
                )

            self._consecutive_misses += 1

        # 4. 阶段 B：冷启动或连续失锁时执行全局 Re-sync（受冷却节拍约束）
        need_resync = (not self._filter.initialized) or (
            self._consecutive_misses >= cfg.max_consecutive_misses
            and self._frames_since_resync >= cfg.resync_cooldown_frames
        )
        if need_resync:
            self._frames_since_resync = 0
            self._last_locate_ran_global_resync = True
            gx, gy, gscore, ir = self._global_resync(patch)
            if gx is not None and gscore >= cfg.resync_min_verify_score:
                self._filter.reset(gx, gy, ts)
                self._prev_patch = patch
                self._consecutive_misses = 0
                self._resync_frames += 1
                conf_level = ConfidenceLevel.HIGH if gscore >= cfg.high_conf_score else ConfidenceLevel.MEDIUM
                elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
                return PoseEstimate(
                    coord=self.transform.pixel_to_world(gx, gy),
                    heading_deg=heading_deg,
                    confidence_level=conf_level,
                    score=round(gscore, 4),
                    motion_consistent=True,
                    source='minimap_resync',
                    timestamp_monotonic=ts,
                    reason='global_resync_locked',
                    raw_match_score=round(gscore, 4),
                    affine_inlier_ratio=round(ir, 4),
                    tracking_mode='resync',
                    velocity_px_s=(0.0, 0.0),
                    locate_ms=elapsed,
                )

        # 5. 定位失败：严禁伪造坐标
        elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
        return PoseEstimate(
            coord=None,
            heading_deg=heading_deg,
            confidence_level=ConfidenceLevel.LOST,
            score=0.0,
            motion_consistent=False,
            source='minimap_locator',
            timestamp_monotonic=ts,
            reason='localization_lost',
            raw_match_score=0.0,
            affine_inlier_ratio=motion.inlier_ratio,
            tracking_mode='lost',
            velocity_px_s=(round(self._filter.vx, 3), round(self._filter.vy, 3)),
            locate_ms=elapsed,
        )
