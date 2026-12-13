"""固定位置模板使用与前台截屏一致的 960×540 坐标。"""

from pathlib import Path

import cv2
import numpy as np

from core.contracts import NORM_HEIGHT, NORM_WIDTH

FULL_HD = (1920, 1080)


def load_reference(path):
    """读取客户区截图，拒绝未经标定的画幅，避免拉伸后错点。"""
    data = Path(path).read_bytes()
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if frame is None:
        raise ValueError(f'无法读取截图：{path}')
    size = frame.shape[1], frame.shape[0]
    if size == FULL_HD:
        return cv2.resize(frame, (NORM_WIDTH, NORM_HEIGHT), interpolation=cv2.INTER_AREA)
    if size != (NORM_WIDTH, NORM_HEIGHT):
        raise ValueError(f'截图为 {size[0]}×{size[1]}，需要 1920×1080 或 960×540 客户区画面：{path}')
    return frame
