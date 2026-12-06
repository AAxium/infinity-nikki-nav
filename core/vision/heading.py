"""角色实时朝向角与连续帧角速度估计（零 OK-script 依赖）。

全局角度坐标系约定（与 core/contracts.py 中 PoseEstimate 严格一致）：
  - 在图像坐标系（+x 向右/正东，+y 向下/正南）下，采用标准平面导航角：
      * 正东 (+x，向右)  =   0.0°
      * 正北 (-y，向上)  = +90.0°
      * 正西 (-x，向左)  = -180.0°（归一化区间 [-180.0, 180.0)）
      * 正南 (+y，向下)  = -90.0°
  - 逆时针旋转为正：`heading_deg = wrap_angle_deg(degrees(atan2(-dy, dx)))`
  - 跨 -180°/+180° 边界的最小有符号角差由 `angular_diff_deg(curr, prev)` 计算，
    保证角速度 `angular_velocity_dps` 在任意边界处连续无跳变。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Optional, Tuple

import cv2
import numpy as np

from core.contracts import HeadingEstimate, MinimapPatch


def wrap_angle_deg(angle_deg: float) -> float:
    """将任意角度归一化到 [-180.0, 180.0) 区间。"""
    wrapped = (float(angle_deg) + 180.0) % 360.0 - 180.0
    if wrapped >= 180.0:
        wrapped -= 360.0
    return wrapped


def angular_diff_deg(target_deg: float, source_deg: float) -> float:
    """计算 target - source 的最小有符号角度差，返回 [-180.0, 180.0)。"""
    return wrap_angle_deg(float(target_deg) - float(source_deg))


def vector_to_heading_deg(dx: float, dy: float) -> float:
    """将图像坐标系方向向量 (dx 向右, dy 向下) 转换为标准平面角 [-180.0, 180.0)。"""
    return wrap_angle_deg(math.degrees(math.atan2(-float(dy), float(dx))))


@dataclass(frozen=True)
class HeadingConfig:
    """角色朝向角估计配置参数（基于 960x540 小地图标定，全部可配置）。"""

    # 玩家青白色箭头 HSV 阈值（校准自 tests/images/world.png）
    arrow_hsv_low: Tuple[int, int, int] = (75, 25, 180)
    arrow_hsv_high: Tuple[int, int, int] = (110, 175, 255)
    arrow_roi_ratio: float = 0.34         # 中心箭头搜索半径比例（相对小地图半径 R）
    min_arrow_area: float = 14.0          # 960x540 下箭头最小像素面积
    max_arrow_area: float = 520.0
    max_center_offset_ratio: float = 0.22 # 箭头质心距小地图中心最大偏移比例

    # 视野扇形光锥辅助参数（用于 180° 消歧与低箭头质量回退）
    cone_inner_ratio: float = 0.20
    cone_outer_ratio: float = 0.72
    cone_v_min: int = 195
    cone_s_max: int = 95
    cone_min_pixels: int = 18
    cone_min_resultant: float = 0.35      # 极坐标向量合模长下限（衡量方向集中度）
    allow_cone_only_fallback: bool = False  # 默认要求存在中心玩家箭头，防止大地图/弹窗白字误判朝向


class HeadingEstimator:
    """结合中心箭头 PCA 惯性轴 + 尖端/凹陷非对称消歧 + 视野扇形光锥的角色朝向估计器。"""

    def __init__(self, config: Optional[HeadingConfig] = None) -> None:
        self.config = config or HeadingConfig()
        self._prev_heading_deg: Optional[float] = None
        self._prev_ts: Optional[float] = None

    def reset(self) -> None:
        """清空连续帧角速度状态（切换路线/重新初始化时调用）。"""
        self._prev_heading_deg = None
        self._prev_ts = None

    def _update_angular_velocity(
        self,
        heading_deg: Optional[float],
        timestamp_monotonic: float,
    ) -> Optional[float]:
        if heading_deg is None:
            return None
        vel: Optional[float] = None
        if self._prev_heading_deg is not None and self._prev_ts is not None:
            dt = float(timestamp_monotonic) - self._prev_ts
            if dt > 1e-4:
                diff = angular_diff_deg(heading_deg, self._prev_heading_deg)
                vel = round(diff / dt, 3)
        self._prev_heading_deg = heading_deg
        self._prev_ts = float(timestamp_monotonic)
        return vel

    def _estimate_from_cone(
        self,
        hsv: np.ndarray,
        radius: int,
        cfg: HeadingConfig,
    ) -> Tuple[Optional[np.ndarray], float]:
        """利用极坐标角向加权向量估计半透明视野光锥方向，返回 (单位向量[dx,dy], 置信度)。"""
        size = 2 * radius
        cy = radius - 0.5
        cx = radius - 0.5
        yy, xx = np.mgrid[:size, :size]
        dx = xx - cx
        dy = yy - cy
        r = np.hypot(dx, dy)

        ring = (r >= radius * cfg.cone_inner_ratio) & (r <= radius * cfg.cone_outer_ratio)
        v = hsv[:, :, 2]
        s = hsv[:, :, 1]
        # 剔除高饱和彩色点，仅保留低饱和高亮光锥像素
        ring_v = v[ring]
        if ring_v.size == 0:
            return None, 0.0
        adaptive_v = max(float(cfg.cone_v_min), float(np.percentile(ring_v, 82)))
        cone_mask = ring & (v >= adaptive_v) & (s <= cfg.cone_s_max)
        count = int(np.count_nonzero(cone_mask))
        if count < cfg.cone_min_pixels:
            return None, 0.0

        # 按超出背景的亮度加权合成方向向量
        weights = (v[cone_mask].astype(np.float64) - adaptive_v + 1.0)
        ux = dx[cone_mask] / np.maximum(1e-6, r[cone_mask])
        uy = dy[cone_mask] / np.maximum(1e-6, r[cone_mask])
        sum_w = float(weights.sum())
        if sum_w <= 1e-6:
            return None, 0.0
        mx = float(np.dot(weights, ux) / sum_w)
        my = float(np.dot(weights, uy) / sum_w)
        resultant = math.hypot(mx, my)
        if resultant < cfg.cone_min_resultant:
            return None, 0.0
        vec = np.array([mx / resultant, my / resultant], dtype=np.float64)
        conf = max(0.0, min(1.0, (resultant - 0.25) / 0.65))
        return vec, conf

    def _estimate_from_arrow(
        self,
        hsv: np.ndarray,
        radius: int,
        cfg: HeadingConfig,
        cone_vec: Optional[np.ndarray],
        cone_conf: float,
    ) -> Tuple[Optional[np.ndarray], float, str]:
        """从中心青白色玩家箭头提取主轴并用尖端非对称性 + 凹陷 + 光锥消除 180° 歧义。"""
        size = 2 * radius
        roi_r = max(10, int(round(radius * cfg.arrow_roi_ratio)))
        c = radius
        x0, y0 = max(0, c - roi_r), max(0, c - roi_r)
        x1, y1 = min(size, c + roi_r), min(size, c + roi_r)
        sub_hsv = hsv[y0:y1, x0:x1]
        if sub_hsv.size == 0:
            return None, 0.0, 'empty_roi'

        mask = cv2.inRange(sub_hsv, cfg.arrow_hsv_low, cfg.arrow_hsv_high)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not contours:
            return None, 0.0, 'no_arrow_contour'

        roi_cx = (c - 0.5) - x0
        roi_cy = (c - 0.5) - y0
        max_off = max(4.0, radius * cfg.max_center_offset_ratio)

        best_contour = None
        best_dist = 1e9
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if not (cfg.min_arrow_area <= area <= cfg.max_arrow_area):
                continue
            m = cv2.moments(cnt)
            if m['m00'] <= 1e-6:
                continue
            mx = m['m10'] / m['m00']
            my = m['m01'] / m['m00']
            dist = math.hypot(mx - roi_cx, my - roi_cy)
            if dist <= max_off and dist < best_dist:
                best_dist = dist
                best_contour = cnt

        if best_contour is None:
            return None, 0.0, 'arrow_out_of_center'

        # 提取箭头区域内全部前景像素坐标，用于高精度 PCA 主轴与三阶偏度消歧
        comp_mask = np.zeros_like(mask)
        cv2.drawContours(comp_mask, [best_contour], -1, 255, thickness=-1)
        ys, xs = np.nonzero(comp_mask)
        if xs.size < 8:
            return None, 0.0, 'arrow_too_small'

        pts = np.column_stack([xs.astype(np.float64), ys.astype(np.float64)])
        mean = pts.mean(axis=0)
        centered = pts - mean

        # 优先尝试凸包凹陷向量（针对实机 V 形/燕尾形箭头）
        defect_vec = None
        hull = cv2.convexHull(best_contour, returnPoints=False)
        if hull is not None and len(hull) >= 3:
            try:
                defects = cv2.convexityDefects(best_contour, hull)
            except cv2.error:
                defects = None
            if defects is not None and len(defects) > 0:
                start_i, end_i, far_i, depth = max(defects.reshape(-1, 4), key=lambda d: d[3])
                if depth >= 1.5 * 256:
                    cpts = best_contour.reshape(-1, 2).astype(np.float64)
                    back = 0.5 * (cpts[start_i] + cpts[end_i])
                    dv = mean - back
                    dn = float(np.linalg.norm(dv))
                    if dn > 0.5:
                        defect_vec = dv / dn

        # PCA 主轴估计（对长条/等腰三角形/燕尾箭头均有极高角度精度）
        cov = np.cov(centered.T)
        eigvals, eigvecs = np.linalg.eigh(cov)
        l_small, l_large = float(eigvals[0]), float(eigvals[1])
        axis_ratio = l_large / max(1e-6, l_small)

        if axis_ratio >= 1.18:
            axis = eigvecs[:, 1]
            axis = axis / max(1e-6, float(np.linalg.norm(axis)))
            # 180° 消歧：结合尖端伸展非对称性（max_proj vs |min_proj|）、凹陷向量与视野光锥
            proj = centered @ axis
            pos_ext = float(proj.max())
            neg_ext = float(-proj.min())
            skew = float(np.mean(proj ** 3))

            sign_score = 0.0
            # 尖端距质心更远（三角形/箭头尖端在 +axis 一侧）
            if abs(pos_ext - neg_ext) > 0.15:
                sign_score += 2.0 * (1.0 if pos_ext > neg_ext else -1.0)
            if abs(skew) > 1e-3:
                sign_score += 1.0 * (1.0 if skew > 0 else -1.0)
            if defect_vec is not None:
                sign_score += 2.5 * float(np.dot(defect_vec, axis))
            if cone_vec is not None and cone_conf >= 0.35:
                sign_score += 3.0 * cone_conf * float(np.dot(cone_vec, axis))

            vec = axis if sign_score >= 0.0 else -axis
            method = 'arrow_pca_cone' if (cone_vec is not None and cone_conf >= 0.35) else 'arrow_pca'
            # 若存在明确凸包凹陷且与 PCA 高度一致，置信度更高
            conf = min(1.0, 0.55 + 0.18 * min(2.0, axis_ratio - 1.0) + (0.18 if cone_vec is not None else 0.0))
            return vec, round(conf, 4), method

        # 若轮廓近似等宽（PCA 主轴不显著），优先使用凸包凹陷向量（实机燕尾箭头）或光锥
        if defect_vec is not None:
            conf = 0.78 if (cone_vec is None or float(np.dot(defect_vec, cone_vec)) > 0.4) else 0.55
            return defect_vec, round(conf, 4), 'arrow_convexity_defect'

        if cone_vec is not None:
            return cone_vec, round(cone_conf * 0.85, 4), 'cone_fallback'

        return None, 0.0, 'isotropic_arrow'

    def estimate(
        self,
        patch: MinimapPatch,
        timestamp_monotonic: Optional[float] = None,
        config: Optional[HeadingConfig] = None,
    ) -> HeadingEstimate:
        """从 MinimapPatch 解算角色朝向角、置信度与连续帧角速度。"""
        cfg = config or self.config
        ts = float(timestamp_monotonic) if timestamp_monotonic is not None else time.monotonic()

        if patch.is_occluded:
            return HeadingEstimate(
                heading_deg=None,
                heading_confidence=0.0,
                angular_velocity_dps=None,
                timestamp_monotonic=ts,
                method='none',
                reason='minimap_occluded',
            )

        hsv = cv2.cvtColor(patch.crop_bgr, cv2.COLOR_BGR2HSV)
        cone_vec, cone_conf = self._estimate_from_cone(hsv, patch.radius_px, cfg)
        arrow_vec, arrow_conf, method = self._estimate_from_arrow(
            hsv, patch.radius_px, cfg, cone_vec, cone_conf
        )

        chosen_vec = arrow_vec
        chosen_conf = arrow_conf
        reason = 'ok'

        if chosen_vec is None and cfg.allow_cone_only_fallback and cone_vec is not None:
            chosen_vec = cone_vec
            chosen_conf = round(cone_conf * 0.75, 4)
            method = 'cone_only'
            reason = 'arrow_missing_used_cone'
        elif chosen_vec is None:
            return HeadingEstimate(
                heading_deg=None,
                heading_confidence=0.0,
                angular_velocity_dps=None,
                timestamp_monotonic=ts,
                method='none',
                reason=method,
            )

        heading_deg = round(vector_to_heading_deg(float(chosen_vec[0]), float(chosen_vec[1])), 3)
        ang_vel = self._update_angular_velocity(heading_deg, ts)
        return HeadingEstimate(
            heading_deg=heading_deg,
            heading_confidence=round(max(0.0, min(1.0, float(chosen_conf))), 4),
            angular_velocity_dps=ang_vel,
            timestamp_monotonic=ts,
            method=method,
            reason=reason,
        )
