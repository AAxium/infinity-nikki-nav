"""任意分辨率画面自适应归一化与黑边自动裁剪（零 OK-script、零 PySide6 依赖）。

设计要点：
  1. 标准 960×540 且无黑边输入走零拷贝快速直通路径（保证 P1 既有 34 项单测零性能与精度退化）。
  2. 支持自动检测并裁剪上下/左右纯黑信箱边（letterbox / pillarbox）。
  3. 等比缩放至目标高度 H -> 540，兼容 16:9 (960×540)、16:10 (864×540)、
     21:9 (1260×540)、4:3 (720×540) 及任意自定义窗口分辨率。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import cv2
import numpy as np

from core.contracts import NORM_HEIGHT, NORM_WIDTH


@dataclass(frozen=True)
class FrameNormalizerConfig:
    """任意分辨率归一化与黑边裁剪配置。"""

    target_height: int = NORM_HEIGHT
    black_border_thresh: int = 12
    black_border_std_max: float = 2.0
    min_border_crop_px: int = 4
    max_border_ratio: float = 0.28
    require_symmetric_bars: bool = True
    enable_border_crop: bool = True


@dataclass(frozen=True)
class NormalizedFrameResult:
    """归一化帧结果与原始/归一化双向坐标映射参数。"""

    frame_bgr: np.ndarray
    orig_size: Tuple[int, int]                  # (orig_w, orig_h)
    content_bbox: Tuple[int, int, int, int]     # (x0, y0, x1, y1) 在原图中的有效内容区
    norm_size: Tuple[int, int]                  # (norm_w, norm_h)
    scale_factor: float                         # norm_h / content_h
    aspect_ratio: float                         # norm_w / norm_h
    was_fast_passthrough: bool = False

    def norm_to_orig(self, nx: float, ny: float) -> Tuple[float, float]:
        """将归一化画幅像素坐标映射回原始帧像素坐标。"""
        inv = 1.0 / max(1e-9, self.scale_factor)
        return (
            self.content_bbox[0] + float(nx) * inv,
            self.content_bbox[1] + float(ny) * inv,
        )

    def orig_to_norm(self, ox: float, oy: float) -> Tuple[float, float]:
        """将原始帧像素坐标映射至归一化画幅像素坐标。"""
        return (
            (float(ox) - self.content_bbox[0]) * self.scale_factor,
            (float(oy) - self.content_bbox[1]) * self.scale_factor,
        )


class FrameNormalizer:
    """任意分辨率与黑边自适应归一化器（H -> 540 等比缩放）。"""

    def __init__(self, config: Optional[FrameNormalizerConfig] = None) -> None:
        self.config = config or FrameNormalizerConfig()

    def _strip_is_black_bar(self, strip: np.ndarray) -> bool:
        """判断边缘采样条带是否属于低亮度且低方差的纯黑信箱/柱箱边（排除夜景暗天空）。"""
        vals = strip.astype(np.float32)
        if vals.ndim == 2:
            # BGR 近似灰度（快速无拷贝转换）
            vals = 0.114 * vals[:, 0] + 0.587 * vals[:, 1] + 0.299 * vals[:, 2]
        return (
            float(vals.mean()) <= float(self.config.black_border_thresh)
            and float(vals.std()) < float(self.config.black_border_std_max)
        )

    def _has_potential_black_bars(self, frame_bgr: np.ndarray) -> Tuple[bool, bool]:
        """O(1) 步进探测四条外边是否存在候选纯黑信箱/柱箱边，返回 (has_y_bars, has_x_bars)。"""
        h, w = frame_bgr.shape[:2]
        if not self.config.enable_border_crop or h < 32 or w < 32:
            return False, False
        step_x = max(1, w // 64)
        step_y = max(1, h // 64)
        top_ok = self._strip_is_black_bar(frame_bgr[0, ::step_x])
        bot_ok = self._strip_is_black_bar(frame_bgr[-1, ::step_x])
        left_ok = self._strip_is_black_bar(frame_bgr[::step_y, 0])
        right_ok = self._strip_is_black_bar(frame_bgr[::step_y, -1])
        if self.config.require_symmetric_bars:
            return (top_ok and bot_ok), (left_ok and right_ok)
        return (top_ok or bot_ok), (left_ok or right_ok)

    def _detect_content_bbox(
        self,
        frame_bgr: np.ndarray,
        potential_bars: Optional[Tuple[bool, bool]] = None,
    ) -> Tuple[int, int, int, int]:
        h, w = frame_bgr.shape[:2]
        if not self.config.enable_border_crop or h < 32 or w < 32:
            return 0, 0, w, h

        has_y_bars, has_x_bars = (
            potential_bars if potential_bars is not None else self._has_potential_black_bars(frame_bgr)
        )
        if not has_y_bars and not has_x_bars:
            return 0, 0, w, h

        thresh = float(self.config.black_border_thresh)
        std_max = float(self.config.black_border_std_max)
        min_crop = int(self.config.min_border_crop_px)
        max_y_crop = int(h * self.config.max_border_ratio)
        max_x_crop = int(w * self.config.max_border_ratio)

        y0, y1 = 0, h
        if has_y_bars:
            step_x = max(1, w // 128)
            sample_y = frame_bgr[:, ::step_x]
            gray_y = cv2.cvtColor(sample_y, cv2.COLOR_BGR2GRAY) if sample_y.ndim == 3 else sample_y
            row_mean = gray_y.mean(axis=1)
            row_std = gray_y.std(axis=1)
            is_bar_y = (row_mean <= thresh) & (row_std < std_max)
            non_bar_y = np.flatnonzero(~is_bar_y)
            if non_bar_y.size > 0:
                cy0 = int(non_bar_y[0])
                cy1 = int(non_bar_y[-1]) + 1
                top_bar = cy0
                bot_bar = h - cy1
                if self.config.require_symmetric_bars:
                    sym_tol = max(4, int(round(0.15 * max(top_bar, bot_bar))))
                    if (
                        min_crop <= top_bar <= max_y_crop
                        and min_crop <= bot_bar <= max_y_crop
                        and abs(top_bar - bot_bar) <= sym_tol
                    ):
                        y0, y1 = cy0, cy1
                else:
                    if min_crop <= top_bar <= max_y_crop:
                        y0 = cy0
                    if min_crop <= bot_bar <= max_y_crop:
                        y1 = cy1

        x0, x1 = 0, w
        if has_x_bars:
            step_y = max(1, h // 128)
            sample_x = frame_bgr[::step_y, :]
            gray_x = cv2.cvtColor(sample_x, cv2.COLOR_BGR2GRAY) if sample_x.ndim == 3 else sample_x
            col_mean = gray_x.mean(axis=0)
            col_std = gray_x.std(axis=0)
            is_bar_x = (col_mean <= thresh) & (col_std < std_max)
            non_bar_x = np.flatnonzero(~is_bar_x)
            if non_bar_x.size > 0:
                cx0 = int(non_bar_x[0])
                cx1 = int(non_bar_x[-1]) + 1
                left_bar = cx0
                right_bar = w - cx1
                if self.config.require_symmetric_bars:
                    sym_tol = max(4, int(round(0.15 * max(left_bar, right_bar))))
                    if (
                        min_crop <= left_bar <= max_x_crop
                        and min_crop <= right_bar <= max_x_crop
                        and abs(left_bar - right_bar) <= sym_tol
                    ):
                        x0, x1 = cx0, cx1
                else:
                    if min_crop <= left_bar <= max_x_crop:
                        x0 = cx0
                    if min_crop <= right_bar <= max_x_crop:
                        x1 = cx1

        if (x1 - x0) < 32 or (y1 - y0) < 32:
            return 0, 0, w, h
        return x0, y0, x1, y1

    def normalize(self, frame_bgr: np.ndarray) -> NormalizedFrameResult:
        """执行黑边裁剪与等比高度归一化（H -> target_height）。"""
        if frame_bgr is None or frame_bgr.size == 0:
            raise ValueError('输入图像为空，无法执行归一化')

        orig_h, orig_w = frame_bgr.shape[:2]
        potential_bars = self._has_potential_black_bars(frame_bgr)

        # 标准 960×540 且四边无对称纯黑信箱边时，直接零拷贝直通（跳过全帧灰度化与均值扫描）
        if (
            not potential_bars[0]
            and not potential_bars[1]
            and orig_w == NORM_WIDTH
            and orig_h == self.config.target_height
        ):
            return NormalizedFrameResult(
                frame_bgr=frame_bgr,
                orig_size=(orig_w, orig_h),
                content_bbox=(0, 0, orig_w, orig_h),
                norm_size=(orig_w, orig_h),
                scale_factor=1.0,
                aspect_ratio=orig_w / float(orig_h),
                was_fast_passthrough=True,
            )

        x0, y0, x1, y1 = self._detect_content_bbox(frame_bgr, potential_bars=potential_bars)
        has_crop = (x0 != 0 or y0 != 0 or x1 != orig_w or y1 != orig_h)

        if (not has_crop) and orig_w == NORM_WIDTH and orig_h == self.config.target_height:
            return NormalizedFrameResult(
                frame_bgr=frame_bgr,
                orig_size=(orig_w, orig_h),
                content_bbox=(0, 0, orig_w, orig_h),
                norm_size=(orig_w, orig_h),
                scale_factor=1.0,
                aspect_ratio=orig_w / float(orig_h),
                was_fast_passthrough=True,
            )

        cropped = frame_bgr[y0:y1, x0:x1] if has_crop else frame_bgr
        ch, cw = cropped.shape[:2]
        target_h = int(self.config.target_height)
        scale = target_h / float(ch)
        target_w = max(16, int(round(cw * scale)))

        if ch == target_h and cw == target_w:
            norm = cropped
        else:
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            norm = cv2.resize(cropped, (target_w, target_h), interpolation=interp)

        return NormalizedFrameResult(
            frame_bgr=norm,
            orig_size=(orig_w, orig_h),
            content_bbox=(x0, y0, x1, y1),
            norm_size=(target_w, target_h),
            scale_factor=scale,
            aspect_ratio=target_w / float(target_h),
            was_fast_passthrough=False,
        )
