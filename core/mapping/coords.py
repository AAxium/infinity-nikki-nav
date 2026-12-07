"""多模式双向坐标变换引擎（像素坐标 <-> 世界坐标，零 OK-script 依赖）。

支持两种精确标定模型：
  1. 线性缩放偏移模型（linear）:
       wx = px_x * scale_x + offset_x
       wy = px_y * scale_y + offset_y
  2. 2×3 仿射变换模型（affine，兼容旋转、切变与非均匀缩放）:
       [wx, wy]^T = M_px_to_world[:, :2] @ [px_x, px_y]^T + M_px_to_world[:, 2]
     自动求解精确逆矩阵 M_world_to_px，保证正逆变换往返闭环误差 < 1e-12 px。
"""
from __future__ import annotations

import math
from typing import Any, Dict, Sequence, Tuple

import numpy as np

from core.contracts import WorldCoord


def world_distance(a: WorldCoord, b: WorldCoord) -> float:
    """计算同一区域内两个 WorldCoord 的欧氏距离；跨区域时抛出明确 ValueError。"""
    if a.region_id != b.region_id:
        raise ValueError(
            f'禁止对不同区域坐标直接计算欧氏距离: region_a={a.region_id!r}, region_b={b.region_id!r}'
        )
    return math.hypot(float(a.x) - float(b.x), float(a.y) - float(b.y))


class CoordinateTransform:
    """双向像素/世界坐标变换器（支持线性模型与 2×3 仿射模型、单点与向量化批量转换）。"""

    def __init__(
        self,
        *,
        model: str = 'linear',
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
        m_px_to_world: Sequence[Sequence[float]] | np.ndarray | None = None,
    ) -> None:
        mode = str(model).strip().lower()
        if mode not in ('linear', 'affine'):
            raise ValueError(f'不支持的坐标变换模型: {model!r}（仅支持 linear 或 affine）')

        if mode == 'linear':
            sx, sy = float(scale_x), float(scale_y)
            ox, oy = float(offset_x), float(offset_y)
            if abs(sx) <= 1e-12 or abs(sy) <= 1e-12:
                raise ValueError(f'线性缩放因子不能为 0: scale_x={sx}, scale_y={sy}')
            fwd = np.array([[sx, 0.0, ox], [0.0, sy, oy]], dtype=np.float64)
            self._scale_x = sx
            self._scale_y = sy
            self._offset_x = ox
            self._offset_y = oy
        else:
            if m_px_to_world is None:
                raise ValueError('affine 模式必须提供 2×3 正变换矩阵 m_px_to_world')
            fwd = np.asarray(m_px_to_world, dtype=np.float64)
            if fwd.shape != (2, 3):
                raise ValueError(f'm_px_to_world 必须为 (2, 3) 形状，实际为 {fwd.shape}')
            if not np.all(np.isfinite(fwd)):
                raise ValueError('m_px_to_world 包含非有限数值 (NaN/Inf)')
            self._scale_x = float(math.hypot(fwd[0, 0], fwd[1, 0]))
            self._scale_y = float(math.hypot(fwd[0, 1], fwd[1, 1]))
            self._offset_x = float(fwd[0, 2])
            self._offset_y = float(fwd[1, 2])

        A = fwd[:, :2]
        t = fwd[:, 2]
        det = float(np.linalg.det(A))
        if abs(det) <= 1e-12:
            raise ValueError(f'坐标变换矩阵奇异不可逆 (det={det})')

        A_inv = np.linalg.inv(A)
        t_inv = -(A_inv @ t)
        inv = np.hstack([A_inv, t_inv.reshape(2, 1)])

        self._model: str = mode
        self._m_px_to_world: np.ndarray = fwd
        self._m_world_to_px: np.ndarray = inv
        self._det: float = det

    # ---------------- 工厂方法 ----------------

    @classmethod
    def from_linear(
        cls,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
    ) -> 'CoordinateTransform':
        return cls(
            model='linear',
            scale_x=scale_x,
            scale_y=scale_y,
            offset_x=offset_x,
            offset_y=offset_y,
        )

    @classmethod
    def from_affine(cls, m_px_to_world: Sequence[Sequence[float]] | np.ndarray) -> 'CoordinateTransform':
        return cls(model='affine', m_px_to_world=m_px_to_world)

    @classmethod
    def from_origin_offset(
        cls,
        origin_px: Tuple[float, float] = (537.0, 373.0),
        world_per_px: float = 1.0,
    ) -> 'CoordinateTransform':
        """兼容 map_frame.py 约定：wx = (px - origin_x) * world_per_px。"""
        s = float(world_per_px)
        return cls.from_linear(
            scale_x=s,
            scale_y=s,
            offset_x=-float(origin_px[0]) * s,
            offset_y=-float(origin_px[1]) * s,
        )

    # ---------------- 属性 ----------------

    @property
    def model(self) -> str:
        return self._model

    @property
    def m_px_to_world(self) -> np.ndarray:
        return self._m_px_to_world.copy()

    @property
    def m_world_to_px(self) -> np.ndarray:
        return self._m_world_to_px.copy()

    @property
    def world_units_per_pixel(self) -> float:
        """每像素对应的世界坐标单位标度（几何平均 √|det(A)|）。"""
        return math.sqrt(abs(self._det))

    @property
    def meters_per_pixel(self) -> float:
        """与 world_units_per_pixel 等价的标度别名。"""
        return self.world_units_per_pixel

    # ---------------- 单点与批量双向变换 ----------------

    def pixel_to_world(
        self,
        px_x: float,
        px_y: float,
        region_id: str = 'default',
        layer: int = 0,
    ) -> WorldCoord:
        M = self._m_px_to_world
        wx = float(M[0, 0] * px_x + M[0, 1] * px_y + M[0, 2])
        wy = float(M[1, 0] * px_x + M[1, 1] * px_y + M[1, 2])
        return WorldCoord(
            region_id=str(region_id),
            x=wx,
            y=wy,
            layer=int(layer),
            coord_space='world',
        )

    def world_to_pixel(self, coord: WorldCoord) -> Tuple[float, float]:
        M_inv = self._m_world_to_px
        px = float(M_inv[0, 0] * coord.x + M_inv[0, 1] * coord.y + M_inv[0, 2])
        py = float(M_inv[1, 0] * coord.x + M_inv[1, 1] * coord.y + M_inv[1, 2])
        return px, py

    def batch_pixel_to_world(self, points: np.ndarray) -> np.ndarray:
        """批量将 (N, 2) 像素点转换为 (N, 2) 世界坐标数组。"""
        pts = np.asarray(points, dtype=np.float64)
        if pts.size == 0:
            return np.empty((0, 2), dtype=np.float64)
        if pts.ndim != 2 or pts.shape[1] != 2:
            raise ValueError(f'期望 (N, 2) 点集，实际 shape={pts.shape}')
        A = self._m_px_to_world[:, :2]
        t = self._m_px_to_world[:, 2]
        return pts @ A.T + t

    def batch_world_to_pixel(self, points: np.ndarray) -> np.ndarray:
        """批量将 (N, 2) 世界坐标点转换为 (N, 2) 像素坐标数组。"""
        pts = np.asarray(points, dtype=np.float64)
        if pts.size == 0:
            return np.empty((0, 2), dtype=np.float64)
        if pts.ndim != 2 or pts.shape[1] != 2:
            raise ValueError(f'期望 (N, 2) 点集，实际 shape={pts.shape}')
        A_inv = self._m_world_to_px[:, :2]
        t_inv = self._m_world_to_px[:, 2]
        return pts @ A_inv.T + t_inv

    @staticmethod
    def world_distance(a: WorldCoord, b: WorldCoord) -> float:
        """计算同区域两点世界距离（跨区域抛 ValueError）。"""
        return world_distance(a, b)

    # ---------------- JSON 序列化 ----------------

    def to_dict(self) -> Dict[str, Any]:
        if self._model == 'linear':
            return {
                'model': 'linear',
                'scale_x': self._scale_x,
                'scale_y': self._scale_y,
                'offset_x': self._offset_x,
                'offset_y': self._offset_y,
            }
        return {
            'model': 'affine',
            'm_px_to_world': self._m_px_to_world.tolist(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'CoordinateTransform':
        if not isinstance(data, dict):
            raise ValueError('CoordinateTransform.from_dict 需要 dict 参数')
        model = str(data.get('model', 'linear')).lower()
        if model == 'linear':
            return cls.from_linear(
                scale_x=float(data.get('scale_x', 1.0)),
                scale_y=float(data.get('scale_y', 1.0)),
                offset_x=float(data.get('offset_x', 0.0)),
                offset_y=float(data.get('offset_y', 0.0)),
            )
        if model == 'affine':
            return cls.from_affine(data['m_px_to_world'])
        raise ValueError(f'未知坐标变换模型: {model!r}')
