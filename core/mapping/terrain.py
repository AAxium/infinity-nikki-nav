"""地形通行代价网格与运行时动态障碍层（零 OK-script 依赖）。

提供：
  - TerrainType       : 地形类型枚举与默认通行代价映射
  - DynamicObstacle   : 运行时受阻/惩罚热区（支持软惩罚、硬阻断与 TTL 过期）
  - TerrainMap        : 绑定 RegionDescriptor 的二维地形通行网格，提供坐标/栅格映射、
                        底图掩膜与色彩规则提取、动态障碍管理、通行代价查询、视线检测与序列化
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
import math
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from core.contracts import WorldCoord
from core.mapping.region import RegionDescriptor


class TerrainType(IntEnum):
    """地形语义类型（以 uint8 编码存入二维栅格）。"""

    ROAD = 0
    FLAT_GRASS = 1
    ROUGH_SLOPE = 2
    SHALLOW_WATER = 3
    DEEP_WATER = 4
    CLIFF_IMPASSABLE = 5
    UNKNOWN = 6


DEFAULT_TERRAIN_COSTS: Dict[TerrainType, float] = {
    TerrainType.ROAD: 1.0,
    TerrainType.FLAT_GRASS: 1.15,
    TerrainType.ROUGH_SLOPE: 1.6,
    TerrainType.SHALLOW_WATER: 2.2,
    TerrainType.DEEP_WATER: math.inf,
    TerrainType.CLIFF_IMPASSABLE: math.inf,
    TerrainType.UNKNOWN: 1.3,
}


def terrain_default_cost(terrain_type: TerrainType | int) -> float:
    """查询指定地形类型的默认通行代价。"""
    t = TerrainType(int(terrain_type))
    return DEFAULT_TERRAIN_COSTS[t]


@dataclass(frozen=True)
class DynamicObstacle:
    """运行时动态障碍（软惩罚区或硬阻断区，用于卡死/受阻后即时触发重规划）。"""

    obstacle_id: str
    region_id: str
    center: WorldCoord
    radius_world: float
    penalty_cost: float = 5.0
    is_hard_block: bool = False
    reason: str = ''
    created_at: float = 0.0
    expires_at: Optional[float] = None

    def __post_init__(self) -> None:
        if not self.obstacle_id or not str(self.obstacle_id).strip():
            raise ValueError('obstacle_id 不能为空')
        if self.center.region_id != self.region_id:
            raise ValueError(
                f'DynamicObstacle 区域不一致: region_id={self.region_id!r}, '
                f'center.region_id={self.center.region_id!r}'
            )
        if not math.isfinite(float(self.radius_world)) or float(self.radius_world) <= 0.0:
            raise ValueError(f'radius_world 必须为正有限数: {self.radius_world}')
        if not self.is_hard_block and (
            not math.isfinite(float(self.penalty_cost)) or float(self.penalty_cost) < 0.0
        ):
            raise ValueError(f'软障碍 penalty_cost 必须为非负有限数: {self.penalty_cost}')

    def is_expired(self, now_monotonic: float) -> bool:
        return self.expires_at is not None and float(now_monotonic) >= float(self.expires_at)

    def intersects_segment(self, a: WorldCoord, b: WorldCoord) -> bool:
        return _segment_intersects_circle(
            a.x, a.y, b.x, b.y, self.center.x, self.center.y, self.radius_world
        )

    def contains_xy(self, x: float, y: float) -> bool:
        dx = float(x) - float(self.center.x)
        dy = float(y) - float(self.center.y)
        return (dx * dx + dy * dy) <= (float(self.radius_world) * float(self.radius_world))

    def to_dict(self) -> Dict[str, Any]:
        return {
            'obstacle_id': self.obstacle_id,
            'region_id': self.region_id,
            'center': {
                'region_id': self.center.region_id,
                'x': float(self.center.x),
                'y': float(self.center.y),
                'layer': int(self.center.layer),
                'coord_space': self.center.coord_space,
            },
            'radius_world': float(self.radius_world),
            'penalty_cost': float(self.penalty_cost) if math.isfinite(float(self.penalty_cost)) else None,
            'is_hard_block': bool(self.is_hard_block),
            'reason': self.reason,
            'created_at': float(self.created_at),
            'expires_at': float(self.expires_at) if self.expires_at is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'DynamicObstacle':
        c = data['center']
        center = WorldCoord(
            region_id=str(c['region_id']),
            x=float(c['x']),
            y=float(c['y']),
            layer=int(c.get('layer', 0)),
            coord_space=str(c.get('coord_space', 'world')),
        )
        raw_penalty = data.get('penalty_cost')
        penalty = math.inf if raw_penalty is None else float(raw_penalty)
        return cls(
            obstacle_id=str(data['obstacle_id']),
            region_id=str(data['region_id']),
            center=center,
            radius_world=float(data['radius_world']),
            penalty_cost=penalty,
            is_hard_block=bool(data.get('is_hard_block', False)),
            reason=str(data.get('reason', '')),
            created_at=float(data.get('created_at', 0.0)),
            expires_at=float(data['expires_at']) if data.get('expires_at') is not None else None,
        )


def _segment_intersects_circle(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    cx: float,
    cy: float,
    radius: float,
) -> bool:
    """判断线段 AB 是否与圆 (C, radius) 相交。"""
    vx = bx - ax
    vy = by - ay
    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq <= 1e-12:
        dx = ax - cx
        dy = ay - cy
        return (dx * dx + dy * dy) <= radius * radius
    t = ((cx - ax) * vx + (cy - ay) * vy) / seg_len_sq
    t = max(0.0, min(1.0, t))
    px = ax + t * vx
    py = ay + t * vy
    dx = px - cx
    dy = py - cy
    return (dx * dx + dy * dy) <= radius * radius


def _bresenham_cells(x0: int, y0: int, x1: int, y1: int) -> List[Tuple[int, int]]:
    """标准整数 Bresenham 栅格射线采样（包含起终点）。"""
    cells: List[Tuple[int, int]] = []
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    cx, cy = x0, y0
    while True:
        cells.append((cx, cy))
        if cx == x1 and cy == y1:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            cx += sx
        if e2 < dx:
            err += dx
            cy += sy
    return cells


class TerrainMap:
    """绑定区域元数据的二维地形通行代价与动态障碍图。"""

    def __init__(
        self,
        region: RegionDescriptor,
        cell_size_world: float = 4.0,
        terrain_grid: Optional[np.ndarray] = None,
        base_cost_grid: Optional[np.ndarray] = None,
        default_terrain: TerrainType = TerrainType.FLAT_GRASS,
    ) -> None:
        cs = float(cell_size_world)
        if not math.isfinite(cs) or cs <= 0.0:
            raise ValueError(f'cell_size_world 必须为正有限数: {cell_size_world}')

        self._region: RegionDescriptor = region
        self._cell_size_world: float = cs
        bounds = region.bounds
        span_x = max(cs, float(bounds.max_x) - float(bounds.min_x))
        span_y = max(cs, float(bounds.max_y) - float(bounds.min_y))

        if terrain_grid is not None:
            t_arr = np.asarray(terrain_grid, dtype=np.uint8)
            if t_arr.ndim != 2 or t_arr.shape[0] <= 0 or t_arr.shape[1] <= 0:
                raise ValueError(f'terrain_grid 必须为非空二维数组: {t_arr.shape}')
            self._grid_height, self._grid_width = int(t_arr.shape[0]), int(t_arr.shape[1])
            self._terrain_grid = t_arr.copy()
        elif base_cost_grid is not None:
            c_arr = np.asarray(base_cost_grid, dtype=np.float32)
            if c_arr.ndim != 2 or c_arr.shape[0] <= 0 or c_arr.shape[1] <= 0:
                raise ValueError(f'base_cost_grid 必须为非空二维数组: {c_arr.shape}')
            self._grid_height, self._grid_width = int(c_arr.shape[0]), int(c_arr.shape[1])
            self._terrain_grid = np.full(
                (self._grid_height, self._grid_width),
                int(default_terrain),
                dtype=np.uint8,
            )
            self._terrain_grid[~np.isfinite(c_arr)] = int(TerrainType.CLIFF_IMPASSABLE)
        else:
            self._grid_width = max(1, int(math.ceil(span_x / cs)))
            self._grid_height = max(1, int(math.ceil(span_y / cs)))
            self._terrain_grid = np.full(
                (self._grid_height, self._grid_width),
                int(default_terrain),
                dtype=np.uint8,
            )

        if base_cost_grid is not None:
            c_arr = np.asarray(base_cost_grid, dtype=np.float32)
            if c_arr.shape != (self._grid_height, self._grid_width):
                raise ValueError(
                    f'base_cost_grid 形状 {c_arr.shape} 与栅格 {(self._grid_height, self._grid_width)} 不一致'
                )
            self._base_cost_grid = c_arr.copy()
        else:
            self._base_cost_grid = self._build_cost_grid_from_terrain(self._terrain_grid)

        self._dynamic_obstacles: Dict[str, DynamicObstacle] = {}

    @staticmethod
    def _build_cost_grid_from_terrain(terrain_grid: np.ndarray) -> np.ndarray:
        lut = np.full(256, DEFAULT_TERRAIN_COSTS[TerrainType.UNKNOWN], dtype=np.float32)
        for t, cost in DEFAULT_TERRAIN_COSTS.items():
            lut[int(t)] = np.float32(cost)
        return lut[terrain_grid]

    # ---------------- 工厂构造方法 ----------------

    @classmethod
    def create_passable_default(
        cls,
        region: RegionDescriptor,
        cell_size_world: float = 4.0,
        default_terrain: TerrainType = TerrainType.FLAT_GRASS,
    ) -> 'TerrainMap':
        """快速构建默认全通网格，便于初始化尚未标注地形的新区域。"""
        return cls(
            region=region,
            cell_size_world=cell_size_world,
            default_terrain=default_terrain,
        )

    @classmethod
    def from_terrain_grid(
        cls,
        region: RegionDescriptor,
        terrain_grid: np.ndarray,
        cell_size_world: float = 4.0,
    ) -> 'TerrainMap':
        return cls(region=region, cell_size_world=cell_size_world, terrain_grid=terrain_grid)

    @classmethod
    def from_cost_grid(
        cls,
        region: RegionDescriptor,
        cost_grid: np.ndarray,
        cell_size_world: float = 4.0,
    ) -> 'TerrainMap':
        return cls(region=region, cell_size_world=cell_size_world, base_cost_grid=cost_grid)

    @classmethod
    def from_impassable_mask(
        cls,
        region: RegionDescriptor,
        impassable_mask: np.ndarray,
        cell_size_world: float = 4.0,
        default_terrain: TerrainType = TerrainType.FLAT_GRASS,
        blocked_terrain: TerrainType = TerrainType.CLIFF_IMPASSABLE,
    ) -> 'TerrainMap':
        """从底图或栅格尺寸的不可通行掩膜（非 0 表示不可通行）构造地形图。"""
        mask = np.asarray(impassable_mask)
        if mask.ndim != 2 or mask.shape[0] <= 0 or mask.shape[1] <= 0:
            raise ValueError(f'impassable_mask 必须为非空二维数组: {mask.shape}')
        tmap = cls.create_passable_default(
            region=region,
            cell_size_world=cell_size_world,
            default_terrain=default_terrain,
        )
        mask_u8 = (mask > 0).astype(np.uint8)
        if mask_u8.shape != (tmap.grid_height, tmap.grid_width):
            mask_u8 = cv2.resize(
                mask_u8,
                (tmap.grid_width, tmap.grid_height),
                interpolation=cv2.INTER_NEAREST,
            )
        tmap._terrain_grid[mask_u8 > 0] = int(blocked_terrain)
        tmap._base_cost_grid = tmap._build_cost_grid_from_terrain(tmap._terrain_grid)
        return tmap

    @classmethod
    def from_base_map_color_rules(
        cls,
        region: RegionDescriptor,
        bgr_image: np.ndarray,
        cell_size_world: float = 4.0,
        deep_water_hsv_low: Tuple[int, int, int] = (95, 70, 20),
        deep_water_hsv_high: Tuple[int, int, int] = (130, 255, 165),
        cliff_dark_v_max: int = 25,
    ) -> 'TerrainMap':
        """基于底图 BGR 色彩规则粗提取深水与悬崖/虚空不可通行区域。"""
        img = np.asarray(bgr_image)
        if img.ndim != 3 or img.shape[2] != 3:
            raise ValueError(f'bgr_image 必须为 HxWx3 图像: {img.shape}')
        tmap = cls.create_passable_default(
            region=region,
            cell_size_world=cell_size_world,
            default_terrain=TerrainType.FLAT_GRASS,
        )
        resized = cv2.resize(
            img,
            (tmap.grid_width, tmap.grid_height),
            interpolation=cv2.INTER_AREA,
        )
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        water_mask = cv2.inRange(
            hsv,
            np.array(deep_water_hsv_low, dtype=np.uint8),
            np.array(deep_water_hsv_high, dtype=np.uint8),
        )
        cliff_mask = (hsv[:, :, 2] <= int(cliff_dark_v_max))
        tmap._terrain_grid[water_mask > 0] = int(TerrainType.DEEP_WATER)
        tmap._terrain_grid[cliff_mask] = int(TerrainType.CLIFF_IMPASSABLE)
        tmap._base_cost_grid = tmap._build_cost_grid_from_terrain(tmap._terrain_grid)
        return tmap

    # ---------------- 属性与基础访问 ----------------

    @property
    def region(self) -> RegionDescriptor:
        return self._region

    @property
    def region_id(self) -> str:
        return self._region.region_id

    @property
    def cell_size_world(self) -> float:
        return self._cell_size_world

    @property
    def grid_width(self) -> int:
        return self._grid_width

    @property
    def grid_height(self) -> int:
        return self._grid_height

    @property
    def terrain_grid(self) -> np.ndarray:
        return self._terrain_grid

    @property
    def base_cost_grid(self) -> np.ndarray:
        return self._base_cost_grid

    def in_bounds(self, gx: int, gy: int) -> bool:
        return 0 <= int(gx) < self._grid_width and 0 <= int(gy) < self._grid_height

    # ---------------- 坐标与栅格双向映射 ----------------

    def world_to_grid(self, coord: WorldCoord) -> Tuple[int, int]:
        if coord.region_id != self._region.region_id:
            raise ValueError(
                f'跨区域栅格转换被拒绝: TerrainMap={self._region.region_id!r}, '
                f'coord={coord.region_id!r}'
            )
        b = self._region.bounds
        gx = int(math.floor((float(coord.x) - float(b.min_x)) / self._cell_size_world))
        gy = int(math.floor((float(coord.y) - float(b.min_y)) / self._cell_size_world))
        return gx, gy

    def grid_to_world(self, gx: int, gy: int) -> WorldCoord:
        b = self._region.bounds
        # 默认网格行列数向上取整，最右列与最下行可能只有一部分在地图内。
        size = self._cell_size_world
        left = float(b.min_x) + float(gx) * size
        top = float(b.min_y) + float(gy) * size
        width = min(size, b.max_x - left) if left < b.max_x else size
        height = min(size, b.max_y - top) if top < b.max_y else size
        wx, wy = left + width / 2, top + height / 2
        return WorldCoord(
            region_id=self._region.region_id,
            x=wx,
            y=wy,
            layer=0,
            coord_space='world',
        )

    # ---------------- 静态网格编辑 ----------------

    def set_cell_terrain(self, gx: int, gy: int, terrain: TerrainType) -> None:
        if not self.in_bounds(gx, gy):
            raise IndexError(f'栅格索引越界: ({gx}, {gy}) not in ({self._grid_width}, {self._grid_height})')
        t = TerrainType(int(terrain))
        self._terrain_grid[gy, gx] = int(t)
        self._base_cost_grid[gy, gx] = np.float32(DEFAULT_TERRAIN_COSTS[t])

    def set_rect_terrain(
        self,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        terrain: TerrainType,
    ) -> None:
        """批量设置闭区间 [gx0, gx1] x [gy0, gy1] 内的地形类型（自动裁剪至合法范围）。"""
        x0 = max(0, min(gx0, gx1))
        x1 = min(self._grid_width - 1, max(gx0, gx1))
        y0 = max(0, min(gy0, gy1))
        y1 = min(self._grid_height - 1, max(gy0, gy1))
        if x0 > x1 or y0 > y1:
            return
        t = TerrainType(int(terrain))
        self._terrain_grid[y0 : y1 + 1, x0 : x1 + 1] = int(t)
        self._base_cost_grid[y0 : y1 + 1, x0 : x1 + 1] = np.float32(DEFAULT_TERRAIN_COSTS[t])

    def get_cell_terrain(self, gx: int, gy: int) -> TerrainType:
        if not self.in_bounds(gx, gy):
            return TerrainType.CLIFF_IMPASSABLE
        return TerrainType(int(self._terrain_grid[gy, gx]))

    # ---------------- 动态障碍管理 ----------------

    def add_dynamic_obstacle(self, obstacle: DynamicObstacle) -> None:
        if obstacle.region_id != self._region.region_id:
            raise ValueError(
                f'动态障碍区域不匹配: TerrainMap={self._region.region_id!r}, '
                f'obstacle={obstacle.region_id!r}'
            )
        self._dynamic_obstacles[obstacle.obstacle_id] = obstacle

    def remove_dynamic_obstacle(self, obstacle_id: str) -> bool:
        return self._dynamic_obstacles.pop(obstacle_id, None) is not None

    def prune_expired(self, now_monotonic: float) -> int:
        expired_ids = [
            oid for oid, obs in self._dynamic_obstacles.items()
            if obs.is_expired(now_monotonic)
        ]
        for oid in expired_ids:
            del self._dynamic_obstacles[oid]
        return len(expired_ids)

    def clear_dynamic_obstacles(self) -> int:
        count = len(self._dynamic_obstacles)
        self._dynamic_obstacles.clear()
        return count

    def list_dynamic_obstacles(
        self,
        now_monotonic: Optional[float] = None,
    ) -> List[DynamicObstacle]:
        if now_monotonic is None:
            return list(self._dynamic_obstacles.values())
        return [
            obs for obs in self._dynamic_obstacles.values()
            if not obs.is_expired(now_monotonic)
        ]

    # ---------------- 高频通行性与代价查询 ----------------

    def _dynamic_obstacle_delta(
        self,
        x: float,
        y: float,
        now_monotonic: Optional[float] = None,
    ) -> float:
        if not self._dynamic_obstacles:
            return 0.0
        extra = 0.0
        for obs in self._dynamic_obstacles.values():
            if now_monotonic is not None and obs.is_expired(now_monotonic):
                continue
            if obs.contains_xy(x, y):
                if obs.is_hard_block:
                    return math.inf
                extra += float(obs.penalty_cost)
        return extra

    def get_grid_cost(
        self,
        gx: int,
        gy: int,
        now_monotonic: Optional[float] = None,
    ) -> float:
        if not self.in_bounds(gx, gy):
            return math.inf
        base = float(self._base_cost_grid[gy, gx])
        if not math.isfinite(base):
            return math.inf
        if not self._dynamic_obstacles:
            return base
        center = self.grid_to_world(gx, gy)
        delta = self._dynamic_obstacle_delta(center.x, center.y, now_monotonic=now_monotonic)
        return math.inf if not math.isfinite(delta) else (base + delta)

    def is_grid_passable(
        self,
        gx: int,
        gy: int,
        now_monotonic: Optional[float] = None,
    ) -> bool:
        return math.isfinite(self.get_grid_cost(gx, gy, now_monotonic=now_monotonic))

    def get_traversal_cost(
        self,
        coord: WorldCoord,
        now_monotonic: Optional[float] = None,
    ) -> float:
        if coord.region_id != self._region.region_id:
            return math.inf
        if not self._region.bounds.contains(coord):
            return math.inf
        gx, gy = self.world_to_grid(coord)
        if not self.in_bounds(gx, gy):
            return math.inf
        base = float(self._base_cost_grid[gy, gx])
        if not math.isfinite(base):
            return math.inf
        delta = self._dynamic_obstacle_delta(coord.x, coord.y, now_monotonic=now_monotonic)
        return math.inf if not math.isfinite(delta) else (base + delta)

    def is_passable(
        self,
        coord: WorldCoord,
        now_monotonic: Optional[float] = None,
    ) -> bool:
        return math.isfinite(self.get_traversal_cost(coord, now_monotonic=now_monotonic))

    def is_line_of_sight_clear(
        self,
        start: WorldCoord,
        end: WorldCoord,
        now_monotonic: Optional[float] = None,
        *,
        prevent_corner_cutting: bool = True,
    ) -> bool:
        """按真实端点逐格检验视线，经过格角时可要求两侧均可通行。"""
        if start.region_id != self._region.region_id or end.region_id != self._region.region_id:
            return False
        if not self.is_passable(start, now_monotonic=now_monotonic):
            return False
        if not self.is_passable(end, now_monotonic=now_monotonic):
            return False

        # 先做精确线段-硬障碍圆相交检测，避免细小硬障碍落入栅格间隙被漏检
        for obs in self._dynamic_obstacles.values():
            if not obs.is_hard_block:
                continue
            if now_monotonic is not None and obs.is_expired(now_monotonic):
                continue
            if obs.intersects_segment(start, end):
                return False

        # 按越过网格边界的时间顺序遍历。仅采样两格中心间的像素会漏掉
        # 短暂穿越的格子，并可能在平滑时重新切过 A* 已避开的障碍角。
        x, y = self.world_to_grid(start)
        ex, ey = self.world_to_grid(end)
        sx, sy = (1 if ex > x else -1), (1 if ey > y else -1)
        dx, dy = end.x - start.x, end.y - start.y
        bounds, size = self.region.bounds, self.cell_size_world

        def clear(i: int, j: int) -> bool:
            return self.is_grid_passable(i, j, now_monotonic=now_monotonic)

        if not clear(x, y):
            return False
        while (x, y) != (ex, ey):
            # 已到终点所在列或行的轴不再前进，也不对水平/垂直线做除零运算。
            tx = math.inf if x == ex else (bounds.min_x + (x + (sx > 0)) * size - start.x) / dx
            ty = math.inf if y == ey else (bounds.min_y + (y + (sy > 0)) * size - start.y) / dy
            if math.isclose(tx, ty, rel_tol=1e-12, abs_tol=1e-12):
                if prevent_corner_cutting and not (clear(x + sx, y) and clear(x, y + sy)):
                    return False
                x, y = x + sx, y + sy
            elif tx < ty:
                x += sx
            else:
                y += sy
            if not clear(x, y):
                return False
        return True

    # ---------------- 序列化 ----------------

    def to_dict(self) -> Dict[str, Any]:
        cost_rows: List[List[Optional[float]]] = []
        for row in self._base_cost_grid.tolist():
            cost_rows.append([float(v) if math.isfinite(float(v)) else None for v in row])
        return {
            'region': self._region.to_dict(),
            'cell_size_world': float(self._cell_size_world),
            'grid_size': [self._grid_width, self._grid_height],
            'terrain_grid': self._terrain_grid.tolist(),
            'base_cost_grid': cost_rows,
            'dynamic_obstacles': [obs.to_dict() for obs in self._dynamic_obstacles.values()],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'TerrainMap':
        region = RegionDescriptor.from_dict(data['region'])
        terrain_arr = np.asarray(data['terrain_grid'], dtype=np.uint8)
        raw_cost = data.get('base_cost_grid')
        cost_arr: Optional[np.ndarray] = None
        if raw_cost is not None:
            parsed_rows = [
                [math.inf if v is None else float(v) for v in row]
                for row in raw_cost
            ]
            cost_arr = np.asarray(parsed_rows, dtype=np.float32)
        tmap = cls(
            region=region,
            cell_size_world=float(data['cell_size_world']),
            terrain_grid=terrain_arr,
            base_cost_grid=cost_arr,
        )
        for item in data.get('dynamic_obstacles', []):
            tmap.add_dynamic_obstacle(DynamicObstacle.from_dict(item))
        return tmap
