"""只读数字预览。独立分割字形，不读取当前模板的预期数值。"""

from functools import lru_cache

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _glyph(mask):
    x, y, w, h = cv2.boundingRect(mask)
    if w <= 0 or h <= 0:
        return np.zeros((30, 32), np.float32)
    width = max(1, min(30, round(30 * w / h)))
    out = np.zeros((30, 32), np.float32)
    left = (32 - width) // 2
    crop = mask[y : y + h, x : x + w]
    interp = cv2.INTER_LINEAR if (h < 30 or w < width) else cv2.INTER_AREA
    out[:, left : left + width] = cv2.resize(crop, (width, 30), interpolation=interp)
    return out / 255.0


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
    return np.array(bank, dtype=np.float32)


@lru_cache(maxsize=1)
def _bank_flat():
    bank = _bank()
    digits, samples = bank.shape[:2]
    return np.ascontiguousarray(bank.reshape(digits * samples, -1), dtype=np.float32)


@lru_cache(maxsize=1)
def _bank_energy():
    flat = _bank_flat()
    return np.einsum("ij,ij->i", flat, flat).reshape(_bank().shape[:2])


def _read_mask(mask, bank_flat, bank_sq):
    if np.median(np.concatenate((mask[0], mask[-1], mask[:, 0], mask[:, -1]))) > 0:
        mask = 255 - mask
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    comps = []
    for comp_id in range(1, n):
        x, y, w, h, area = stats[comp_id].tolist()
        if area <= 2:
            continue
        comps.append((x, y, w, h, comp_id))
    if not 1 <= len(comps) <= 9:
        return None
    height = max(c[3] for c in comps)
    comps.sort(key=lambda c: c[0])
    result = ""
    end = 0
    for x, y, w, h, comp_id in comps:
        if (
            x <= end
            or y == 0
            or x + w >= mask.shape[1]
            or y + h >= mask.shape[0]
            or h < max(7, height * 0.75)
            or not 0.12 < w / h < 1.05
        ):
            return None
        end = x + w
        comp_mask = np.where(labels[y : y + h, x:end] == comp_id, np.uint8(255), np.uint8(0))
        flat = _glyph(comp_mask).ravel()
        dot = (bank_flat @ flat).reshape(bank_sq.shape)
        scores = (2.0 * dot / (bank_sq + float(np.dot(flat, flat)))).max(axis=1)
        best, second = scores.argsort()[-2:][::-1]
        if scores[best] < 0.76 or scores[best] - scores[second] < 0.045:
            return None
        result += str(best)
    return result


def read_digits(bgr):
    """返回十进制字符串或 None。限留有空白边缘的单行整数，保留前导零。"""
    arr = np.asarray(bgr)
    if arr.size == 0 or arr.ndim not in (2, 3) or min(arr.shape[:2]) < 8:
        return None
    if arr.ndim == 2:
        gray = arr
    elif arr.shape[2] == 1:
        gray = arr[:, :, 0]
    elif arr.shape[2] == 4:
        gray = cv2.cvtColor(arr, cv2.COLOR_BGRA2GRAY)
    elif arr.shape[2] == 3:
        gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    else:
        return None
    if np.ptp(gray) < 45:
        return None
    bank_flat, bank_sq = _bank_flat(), _bank_energy()
    _, otsu_mask = cv2.threshold(gray, 0, 255, cv2.THRESH_OTSU)
    res = _read_mask(otsu_mask, bank_flat, bank_sq)
    if res is not None:
        return res
    mid = (int(gray.min()) + int(gray.max())) // 2
    _, mid_mask = cv2.threshold(gray, mid, 255, cv2.THRESH_BINARY)
    return _read_mask(mid_mask, bank_flat, bank_sq)
