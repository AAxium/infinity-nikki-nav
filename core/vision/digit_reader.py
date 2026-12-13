"""只读数字预览。独立分割字形，不读取当前模板的预期数值。"""

from functools import lru_cache

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _glyph(mask):
    x, y, w, h = cv2.boundingRect(mask)
    width = max(1, min(30, round(30 * w / h)))
    out = np.zeros((30, 32), np.float32)
    left = (32 - width) // 2
    out[:, left : left + width] = cv2.resize(
        mask[y : y + h, x : x + w], (width, 30), interpolation=cv2.INTER_AREA
    )
    return out / 255


@lru_cache(maxsize=1)
def _bank():
    fonts = [ImageFont.load_default(size=42)]
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            fonts.append(ImageFont.truetype(name, 42))
        except OSError:
            pass
    bank = []
    for digit in "0123456789":
        samples = []
        for face in (cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX):
            for thickness in (1, 2, 3, 4):
                img = np.zeros((64, 64), np.uint8)
                cv2.putText(img, digit, (8, 48), face, 1.5, 255, thickness, cv2.LINE_AA)
                samples.append(img)
        for font in fonts:
            img = Image.new("L", (80, 80))
            ImageDraw.Draw(img).text((5, 5), digit, fill=255, font=font)
            samples.append(np.asarray(img))
        bank.append(
            [
                _glyph(cv2.threshold(img, 127, 255, cv2.THRESH_BINARY)[1])
                for img in samples
            ]
        )
    return np.array(bank)


def read_digits(bgr):
    """返回十进制字符串或 None。限留有空白边缘的单行整数，保留前导零。"""
    if bgr.size == 0 or min(bgr.shape[:2]) < 8:
        return None
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    if np.ptp(gray) < 45:
        return None
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_OTSU)
    if np.median(np.concatenate((mask[0], mask[-1], mask[:, 0], mask[:, -1]))) > 0:
        mask = 255 - mask
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if not 1 < n <= 10:
        return None
    height = max(stats[1:, 3])
    result = ""
    end = 0
    for x, y, w, h, _ in sorted(stats[1:].tolist()):
        if (
            x <= end
            or y == 0
            or x + w >= mask.shape[1]
            or y + h >= mask.shape[0]
            or h < max(10, height * 0.75)
            or not 0.12 < w / h < 1.05
        ):
            return None
        end = x + w
        glyph = _glyph(mask[y : y + h, x:end])
        bank = _bank()
        scores = (
            2
            * (bank * glyph).sum(axis=(2, 3))
            / ((bank**2).sum(axis=(2, 3)) + (glyph**2).sum())
        ).max(axis=1)
        best, second = scores.argsort()[-2:][::-1]
        if scores[best] < 0.76 or scores[best] - scores[second] < 0.045:
            return None
        result += str(best)
    return result
