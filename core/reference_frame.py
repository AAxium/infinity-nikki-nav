"""固定位置模板使用与前台截屏一致的 960×540 坐标。"""

from pathlib import Path

import cv2
import numpy as np

from core.contracts import NORM_HEIGHT, NORM_WIDTH

FULL_HD = (1920, 1080)


def load_source(path):
    """读取客户区截图，拒绝未经标定的画幅，避免拉伸后错点。"""
    data = Path(path).read_bytes()
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if frame is None:
        raise ValueError(f'无法读取截图：{path}')
    size = frame.shape[1], frame.shape[0]
    if size not in (FULL_HD, (NORM_WIDTH, NORM_HEIGHT)):
        raise ValueError(f'截图为 {size[0]}×{size[1]}，需要 1920×1080 或 960×540 客户区画面：{path}')
    return frame


def load_reference(path):
    frame = load_source(path)
    if frame.shape[1] == FULL_HD[0]:
        return cv2.resize(frame, (NORM_WIDTH, NORM_HEIGHT), interpolation=cv2.INTER_AREA)
    return frame


def check_client(size, *, payment=False):
    width, height = size
    if (payment and size != FULL_HD) or width < 960 or height < 540 or width * 9 != height * 16:
        expected = '1920×1080' if payment else '16:9 且至少 960×540'
        raise ValueError(f'游戏客户区为 {width}×{height}，自动操作要求 {expected}')
