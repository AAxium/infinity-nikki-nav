"""独立 2×3 仿射运动估计与小地图帧间位移物理合理性门控器（零 OK-script 依赖）。

数学模型（继承自 tasks/camera_motion.py 的相对位移严谨口径）：
  - 给定前后两帧小地图有效地形掩膜区（terrain_mask == 255）的 2×3 仿射变换：
        p_t = A @ p_{t-1} + t
  - 在小地图中心 c = (cx, cy) 处：
        背景纹理位移: bg_disp = (A @ c + t) - c
        角色相对移动: player_disp = -bg_disp = (c - A @ c) - t
  - 下游 MinimapLocator 使用 player_disp 校验局部模板匹配位移是否符合连续物理运动规律，
    过滤光照突变、特效或误匹配导致的远距离飞点跳变。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional, Tuple

import cv2
import numpy as np


@dataclass(frozen=True)
class AffineMotionConfig:
    """小地图帧间 2×3 仿射运动估计配置。"""

    max_corners: int = 120
    quality_level: float = 0.02
    min_distance_px: float = 5.0
    lk_win_size: int = 15
    lk_max_level: int = 2
    fb_max_error_px: float = 1.5          # 前后向光流一致性误差上限
    ransac_reproj_thresh: float = 2.0
    min_tracked_points: int = 8
    min_inliers: int = 6
    min_inlier_ratio: float = 0.45
    min_scale: float = 0.90
    max_scale: float = 1.10
    max_rotation_deg: float = 12.0        # 固定北向小地图不应出现剧烈帧间旋转


@dataclass(frozen=True)
class AffineMotionResult:
    """两帧小地图地形掩膜区域的仿射运动估计结果。"""

    ok: bool
    degraded: bool
    reason: str
    bg_dx_px: float = 0.0
    bg_dy_px: float = 0.0
    player_dx_px: float = 0.0
    player_dy_px: float = 0.0
    rotation_deg: float = 0.0
    scale: float = 1.0
    affine_matrix: Optional[np.ndarray] = None
    num_tracked: int = 0
    num_inliers: int = 0
    inlier_ratio: float = 0.0


def decompose_partial_affine(M: np.ndarray) -> Tuple[float, float]:
    """从 2×3 相似/部分仿射矩阵分解 (scale, rotation_deg)。"""
    a00, a10 = float(M[0, 0]), float(M[1, 0])
    scale = math.hypot(a00, a10)
    rot_deg = math.degrees(math.atan2(a10, a00))
    return scale, rot_deg


class MinimapMotionEstimator:
    """基于稀疏光流（前向-后向一致性校验）+ RANSAC 2×3 仿射求解的小地图运动估计器。"""

    def __init__(self, config: Optional[AffineMotionConfig] = None) -> None:
        self.config = config or AffineMotionConfig()

    def estimate(
        self,
        prev_gray: np.ndarray,
        curr_gray: np.ndarray,
        prev_mask: Optional[np.ndarray] = None,
        curr_mask: Optional[np.ndarray] = None,
        config: Optional[AffineMotionConfig] = None,
    ) -> AffineMotionResult:
        """估计两帧小地图有效地形区之间的 2×3 仿射变换与平移量。"""
        cfg = config or self.config
        if prev_gray is None or curr_gray is None or prev_gray.shape != curr_gray.shape:
            return AffineMotionResult(ok=False, degraded=True, reason='shape_mismatch')

        h, w = prev_gray.shape[:2]
        center = np.array([(w - 1) / 2.0, (h - 1) / 2.0], dtype=np.float64)

        if prev_mask is not None and curr_mask is not None:
            valid_mask = cv2.bitwise_and(prev_mask, curr_mask)
        elif prev_mask is not None:
            valid_mask = prev_mask
        elif curr_mask is not None:
            valid_mask = curr_mask
        else:
            valid_mask = np.full((h, w), 255, dtype=np.uint8)

        if int(cv2.countNonZero(valid_mask)) < 64:
            return AffineMotionResult(ok=False, degraded=True, reason='insufficient_valid_mask')

        # 1. 在有效地形掩膜内提取角点
        pts0 = cv2.goodFeaturesToTrack(
            prev_gray,
            maxCorners=cfg.max_corners,
            qualityLevel=cfg.quality_level,
            minDistance=cfg.min_distance_px,
            mask=valid_mask,
        )
        if pts0 is None or len(pts0) < cfg.min_tracked_points:
            return AffineMotionResult(
                ok=False, degraded=True, reason='too_few_features',
                num_tracked=0 if pts0 is None else len(pts0),
            )

        lk_params = dict(
            winSize=(cfg.lk_win_size, cfg.lk_win_size),
            maxLevel=cfg.lk_max_level,
            criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03),
        )
        # 2. 前向 + 后向光流一致性过滤
        pts1, st_fwd, _ = cv2.calcOpticalFlowPyrLK(prev_gray, curr_gray, pts0, None, **lk_params)
        if pts1 is None or st_fwd is None:
            return AffineMotionResult(ok=False, degraded=True, reason='optical_flow_failed')
        pts0_back, st_bwd, _ = cv2.calcOpticalFlowPyrLK(curr_gray, prev_gray, pts1, None, **lk_params)
        if pts0_back is None or st_bwd is None:
            return AffineMotionResult(ok=False, degraded=True, reason='optical_flow_back_failed')

        p0_2d = pts0.reshape(-1, 2)
        p1_2d = pts1.reshape(-1, 2)
        p0_back_2d = pts0_back.reshape(-1, 2)
        finite_pts = (
            np.isfinite(p0_2d[:, 0]) & np.isfinite(p0_2d[:, 1])
            & np.isfinite(p1_2d[:, 0]) & np.isfinite(p1_2d[:, 1])
            & np.isfinite(p0_back_2d[:, 0]) & np.isfinite(p0_back_2d[:, 1])
        )
        fb_err = np.full(len(p0_2d), np.inf, dtype=np.float64)
        if np.any(finite_pts):
            fb_err[finite_pts] = np.linalg.norm(
                p0_2d[finite_pts] - p0_back_2d[finite_pts], axis=1
            )
        ok_idx = (
            finite_pts
            & (st_fwd.reshape(-1) == 1)
            & (st_bwd.reshape(-1) == 1)
            & (fb_err <= cfg.fb_max_error_px)
        )

        # 确保跟踪终点（四舍五入后的离散索引）严格落在 valid_mask [0, mw-1] × [0, mh-1] 内
        mh, mw = valid_mask.shape[:2]
        if np.any(ok_idx):
            xs_round = np.round(p1_2d[ok_idx, 0])
            ys_round = np.round(p1_2d[ok_idx, 1])
            in_bounds = (
                np.isfinite(xs_round) & np.isfinite(ys_round)
                & (xs_round >= 0) & (xs_round < mw)
                & (ys_round >= 0) & (ys_round < mh)
            )
            mask_ok = np.zeros(len(xs_round), dtype=bool)
            if np.any(in_bounds):
                xs_safe = xs_round[in_bounds].astype(np.int32)
                ys_safe = ys_round[in_bounds].astype(np.int32)
                mask_ok[in_bounds] = valid_mask[ys_safe, xs_safe] > 0
            idx_list = np.flatnonzero(ok_idx)
            ok_idx[idx_list[~mask_ok]] = False

        src_pts = p0_2d[ok_idx].astype(np.float32)
        dst_pts = p1_2d[ok_idx].astype(np.float32)
        num_tracked = len(src_pts)
        if num_tracked < cfg.min_tracked_points:
            return AffineMotionResult(
                ok=False, degraded=True, reason='too_few_tracked_points',
                num_tracked=num_tracked,
            )

        # 3. RANSAC 求解 2×3 相似/部分仿射矩阵
        M, inliers = cv2.estimateAffinePartial2D(
            src_pts,
            dst_pts,
            method=cv2.RANSAC,
            ransacReprojThreshold=cfg.ransac_reproj_thresh,
            maxIters=500,
            confidence=0.99,
        )
        if M is None or inliers is None:
            return AffineMotionResult(
                ok=False, degraded=True, reason='affine_solve_failed',
                num_tracked=num_tracked,
            )

        num_inliers = int(np.count_nonzero(inliers))
        inlier_ratio = float(num_inliers) / max(1, num_tracked)
        scale, rot_deg = decompose_partial_affine(M)

        if (
            num_inliers < cfg.min_inliers
            or inlier_ratio < cfg.min_inlier_ratio
            or not (cfg.min_scale <= scale <= cfg.max_scale)
            or abs(rot_deg) > cfg.max_rotation_deg
        ):
            return AffineMotionResult(
                ok=False,
                degraded=True,
                reason='affine_degraded',
                rotation_deg=round(rot_deg, 4),
                scale=round(scale, 5),
                affine_matrix=M.astype(np.float64),
                num_tracked=num_tracked,
                num_inliers=num_inliers,
                inlier_ratio=round(inlier_ratio, 4),
            )

        # 精确中心位移计算：bg_disp = (A @ c + t) - c，player_disp = -bg_disp
        A = M[:, :2].astype(np.float64)
        t = M[:, 2].astype(np.float64)
        c_next = A @ center + t
        bg_disp = c_next - center
        player_disp = -bg_disp

        return AffineMotionResult(
            ok=True,
            degraded=False,
            reason='ok',
            bg_dx_px=round(float(bg_disp[0]), 4),
            bg_dy_px=round(float(bg_disp[1]), 4),
            player_dx_px=round(float(player_disp[0]), 4),
            player_dy_px=round(float(player_disp[1]), 4),
            rotation_deg=round(rot_deg, 4),
            scale=round(scale, 5),
            affine_matrix=M.astype(np.float64),
            num_tracked=num_tracked,
            num_inliers=num_inliers,
            inlier_ratio=round(inlier_ratio, 4),
        )

    @staticmethod
    def check_displacement_consistency(
        observed_dx_px: float,
        observed_dy_px: float,
        motion: AffineMotionResult,
        max_residual_px: float = 6.5,
    ) -> Tuple[bool, float]:
        """校验观测位移与仿射运动估计的玩家位移是否物理一致，返回 (consistent, residual_px)。"""
        if not motion.ok:
            return True, 0.0
        residual = math.hypot(
            float(observed_dx_px) - motion.player_dx_px,
            float(observed_dy_px) - motion.player_dy_px,
        )
        return residual <= float(max_residual_px), round(residual, 4)
