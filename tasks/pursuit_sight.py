"""追寻专用实拍匹配。只在分段配置显式开启，不改变心愿或原有模板。"""
import cv2
import numpy as np

from tasks.visual_flow import Markers


def _ink(patch):
    # 白字三通道都亮，尽量去掉半透明底板后变化的地形。
    return np.maximum(patch.min(axis=2).astype(np.float32) - 170, 0)


def _score(actual, patch):
    return cv2.matchTemplate(actual, patch, cv2.TM_CCOEFF_NORMED).max()


class SectionMarkers(Markers):
    def __init__(self, original, spec):
        self.regions = original.regions
        self.native = original.native
        self.hud = spec['hud']
        self.landmarks = spec.get('landmarks', {})
        self.ink = {}
        if not isinstance(self.landmarks, dict):
            raise ValueError('landmarks 应为地标与配套小地图标记的映射')
        reserved = {self.hud, spec['finish'], *spec.get('blocked', [])}
        for name, (_, patch, _) in self.regions.items():
            if name.startswith(('count/', 'part/')):
                ink = _ink(patch)
                if np.count_nonzero(ink >= 15) < 8 or ink.std() < 5:
                    raise ValueError(f'未找到清晰的白色计数笔画 {name}')
                self.ink[name] = ink
        if self.ink.keys() & reserved:
            raise ValueError('计数不能作为界面或完成标记')
        # 同一计数在亮暗背景上压缩后的笔画有差别。仅接收同框、近似的人工标定样本。
        self.variants = {}
        for name, ink in self.ink.items():
            if '@' not in name:
                continue
            base = name.split('@', 1)[0]
            if (base not in self.ink or self.regions[base][0] != self.regions[name][0]
                    or _score(ink, self.ink[base]) < .92):
                raise ValueError(f'计数补充样本与原模板不符 {name}')
            self.variants.setdefault(base, []).append(ink)
        for name, minimap in self.landmarks.items():
            if any(n not in self.regions or n in reserved or n in self.ink
                   for n in (name, minimap)) or minimap in self.landmarks:
                raise ValueError(f'地标需要独立的小地图标记 {name}')
            self.require_independent([name, minimap])
            for n in (name, minimap):
                if min(self.regions[n][1].shape[:2]) < 24:
                    raise ValueError(f'地标和小地图至少需要 24×24 像素 {n}')

    def matches(self, frame, name, *, center=None, numeric=False):
        if center is not None or frame.shape[:2] != (540, 960):
            return super().matches(frame, name, center=center, numeric=numeric)
        box, ref, _ = self.regions[name]
        if name in self.ink:
            actual = _ink(frame[box])
            for expected in (self.ink[name], *self.variants.get(name, ())):
                delta = cv2.boxFilter(cv2.absdiff(actual, expected), -1, (3, 3),
                                      borderType=cv2.BORDER_CONSTANT)
                if delta.max() < 14 and _score(actual, expected) >= .98:
                    return True
            return False
        if name == self.hud:
            return bool(_score(frame[box], ref) >= .85)
        if name in self.landmarks:
            region, patch, _ = self.regions[self.landmarks[name]]
            if _score(frame[region], patch) < .85:
                return False
            y, x = box
            area = frame[max(0, y.start-8):y.stop+8, max(0, x.start-8):x.stop+8]
            return bool(_score(area, ref) >= .78)
        return super().matches(frame, name, numeric=numeric)
