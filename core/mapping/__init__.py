"""独立地图子系统（零 OK-script 依赖，彻底解耦固定路线）。

模块：
  - coords.py    : 多模式双向坐标变换引擎（线性 / 2×3 仿射）与同区域欧氏距离
  - region.py    : 多区域地图元数据、边界框、注册中心与旧 manifest 只读适配
  - terrain.py   : 地形通行代价网格、运行时动态障碍层与视线检测
  - waypoints.py : 传送点（流转之柱）与区域拓扑路网及旧站台只读适配
"""
from core.mapping.coords import CoordinateTransform, world_distance
from core.mapping.region import RegionDescriptor, RegionRegistry, WorldBounds
from core.mapping.terrain import (
    DEFAULT_TERRAIN_COSTS,
    DynamicObstacle,
    TerrainMap,
    TerrainType,
    terrain_default_cost,
)
from core.mapping.waypoints import WaypointEdge, WaypointGraph, WaypointNode

__all__ = [
    'CoordinateTransform',
    'world_distance',
    'WorldBounds',
    'RegionDescriptor',
    'RegionRegistry',
    'TerrainType',
    'DEFAULT_TERRAIN_COSTS',
    'terrain_default_cost',
    'DynamicObstacle',
    'TerrainMap',
    'WaypointNode',
    'WaypointEdge',
    'WaypointGraph',
]
