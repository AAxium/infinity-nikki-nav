"""独立地图子系统：多模式双向坐标变换与多区域元数据注册中心（零 OK-script 依赖）。"""
from core.mapping.coords import CoordinateTransform, world_distance
from core.mapping.region import RegionDescriptor, RegionRegistry, WorldBounds

__all__ = [
    'CoordinateTransform',
    'world_distance',
    'WorldBounds',
    'RegionDescriptor',
    'RegionRegistry',
]
