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
    min_border_crop_px: int = 4
    max_border_ratio: float = 0.28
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

    def _detect_content_bbox(self, frame_bgr: np.ndarray) -> Tuple[int, int, int, int]:
        h, w = frame_bgr.shape[:2]
        if not self.config.enable_border_crop or h < 32 or w < 32:
            return 0, 0, w, h

        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if frame_bgr.ndim == 3 else frame_bgr
        row_mean = gray.mean(axis=1)
        col_mean = gray.mean(axis=0)

        non_black_y = np.flatnonzero(row_mean > self.config.black_border_thresh)
        non_black_x = np.flatnonzero(col_mean > self.config.black_border_thresh)
        if non_black_y.size == 0 or non_black_x.size == 0:
            return 0, 0, w, h

        y0 = int(non_black_y[0])
        y1 = int(non_black_y[-1]) + 1
        x0 = int(non_black_x[0])
        x1 = int(non_black_x[-1]) + 1

        max_y_crop = int(h * self.config.max_border_ratio)
        max_x_crop = int(w * self.config.max_border_ratio)

        if y0 < self.config.min_border_crop_px or y0 > max_y_crop:
            y0 = 0
        if (h - y1) < self.config.min_border_crop_px or (h - y1) > max_y_crop:
            y1 = h
        if x0 < self.config.min_border_crop_px or x0 > max_x_crop:
            x0 = 0
        if (w - x1) < self.config.min_border_crop_px or (w - x1) > max_x_crop:
            x1 = w

        if (x1 - x0) < 32 or (y1 - y0) < 32:
            return 0, 0, w, h
        return x0, y0, x1, y1

    def normalize(self, frame_bgr: np.ndarray) -> NormalizedFrameResult:
        """执行黑边裁剪与等比高度归一化（H -> target_height）。"""
        if frame_bgr is None or frame_bgr.size == 0:
            raise ValueError('输入图像为空，无法执行归一化')

        orig_h, orig_w = frame_bgr.shape[:2]
        x0, y0, x1, y1 = self._detect_content_bbox(frame_bgr)
        has_crop = (x0 != 0 or y0 != 0 or x1 != orig_w or y1 != orig_h)

        # 标准 960×540 且无黑边时快速直通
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
