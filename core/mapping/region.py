"""多区域地图元数据描述与注册中心（零 OK-script 依赖，与固定路线彻底解耦）。

提供：
  - WorldBounds      : 区域世界坐标轴对齐边界（contains / clamp）
  - RegionDescriptor : 单区域完整地图元数据（底图、尺寸、边界、CoordinateTransform、小地图缩放比）
  - RegionRegistry   : 多区域注册、查询、激活切换、JSON 持久化与 routes/_manifest.json 只读适配器
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from core.contracts import RegionMap, WorldCoord
from core.mapping.coords import CoordinateTransform

# 沿用 map_frame.py 的星海总览底图参考原点与默认尺寸（零导入旧模块耦合）
LEGACY_STAR_SEA_ORIGIN_PX: Tuple[float, float] = (537.0, 373.0)
LEGACY_STAR_SEA_SIZE: Tuple[int, int] = (960, 495)


def _read_bgr_image_unicode(path: Path) -> Optional[np.ndarray]:
    """Unicode-safe image loader for Windows paths (avoids cv2.imread ASCII limitation)."""
    if not path.is_file() or path.stat().st_size <= 0:
        return None
    try:
        buf = np.fromfile(str(path), dtype=np.uint8)
        if buf.size == 0:
            return None
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)
    except (OSError, cv2.error):
        return None


@dataclass(frozen=True)
class WorldBounds:
    """区域世界坐标边界框。"""

    min_x: float
    min_y: float
    max_x: float
    max_y: float

    def __post_init__(self) -> None:
        if float(self.min_x) > float(self.max_x) or float(self.min_y) > float(self.max_y):
            raise ValueError(
                f'无效边界框: min=({self.min_x}, {self.min_y}) > max=({self.max_x}, {self.max_y})'
            )

    def contains(self, coord: WorldCoord) -> bool:
        return (
            self.min_x <= float(coord.x) <= self.max_x
            and self.min_y <= float(coord.y) <= self.max_y
        )

    def clamp(self, coord: WorldCoord) -> WorldCoord:
        cx = max(self.min_x, min(self.max_x, float(coord.x)))
        cy = max(self.min_y, min(self.max_y, float(coord.y)))
        return WorldCoord(
            region_id=coord.region_id,
            x=cx,
            y=cy,
            layer=coord.layer,
            coord_space=coord.coord_space,
        )

    def to_dict(self) -> Dict[str, float]:
        return {
            'min_x': float(self.min_x),
            'min_y': float(self.min_y),
            'max_x': float(self.max_x),
            'max_y': float(self.max_y),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'WorldBounds':
        return cls(
            min_x=float(data['min_x']),
            min_y=float(data['min_y']),
            max_x=float(data['max_x']),
            max_y=float(data['max_y']),
        )

    @classmethod
    def from_image_transform(
        cls,
        image_size: Tuple[int, int],
        transform: CoordinateTransform,
    ) -> 'WorldBounds':
        """由底图 (width, height) 的四个角点经坐标变换推导出精确世界边界。"""
        w, h = float(image_size[0]), float(image_size[1])
        corners_px = np.array([[0.0, 0.0], [w, 0.0], [0.0, h], [w, h]], dtype=np.float64)
        corners_w = transform.batch_pixel_to_world(corners_px)
        return cls(
            min_x=float(corners_w[:, 0].min()),
            min_y=float(corners_w[:, 1].min()),
            max_x=float(corners_w[:, 0].max()),
            max_y=float(corners_w[:, 1].max()),
        )


@dataclass
class RegionDescriptor:
    """单区域地图元数据描述（完全独立于固定路线）。"""

    region_id: str
    name: str
    base_map_path: str
    image_size: Tuple[int, int]               # (width, height)
    bounds: WorldBounds
    transform: CoordinateTransform
    minimap_scale: float = 1.0
    calibrated: bool = True
    calibration_rms_px: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.region_id or not str(self.region_id).strip():
            raise ValueError('region_id 不能为空')
        w, h = int(self.image_size[0]), int(self.image_size[1])
        if w <= 0 or h <= 0:
            raise ValueError(f'底图分辨率无效: {self.image_size}')
        self.image_size = (w, h)
        if float(self.minimap_scale) <= 0.0:
            raise ValueError(f'minimap_scale 必须大于 0: {self.minimap_scale}')

    def to_region_map(self) -> RegionMap:
        """转换为全局契约 core.contracts.RegionMap。"""
        return RegionMap(
            region_id=self.region_id,
            name=self.name,
            image_path=self.base_map_path,
            width=self.image_size[0],
            height=self.image_size[1],
            transform_matrix=self.transform.m_px_to_world.tolist(),
            calibration_rms_px=self.calibration_rms_px,
            calibrated=self.calibrated,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            'region_id': self.region_id,
            'name': self.name,
            'base_map_path': self.base_map_path,
            'image_size': [self.image_size[0], self.image_size[1]],
            'bounds': self.bounds.to_dict(),
            'transform': self.transform.to_dict(),
            'minimap_scale': float(self.minimap_scale),
            'calibrated': bool(self.calibrated),
            'calibration_rms_px': self.calibration_rms_px,
            'metadata': dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'RegionDescriptor':
        size = data['image_size']
        return cls(
            region_id=str(data['region_id']),
            name=str(data.get('name') or data['region_id']),
            base_map_path=str(data.get('base_map_path') or ''),
            image_size=(int(size[0]), int(size[1])),
            bounds=WorldBounds.from_dict(data['bounds']),
            transform=CoordinateTransform.from_dict(data['transform']),
            minimap_scale=float(data.get('minimap_scale', 1.0)),
            calibrated=bool(data.get('calibrated', True)),
            calibration_rms_px=(
                float(data['calibration_rms_px'])
                if data.get('calibration_rms_px') is not None else None
            ),
            metadata=dict(data.get('metadata') or {}),
        )


class RegionRegistry:
    """多区域地图注册中心：管理区域注册、激活切换、坐标归属查询与 JSON 持久化。"""

    def __init__(self) -> None:
        self._regions: Dict[str, RegionDescriptor] = {}
        self._active_region_id: Optional[str] = None

    @property
    def active_region_id(self) -> Optional[str]:
        return self._active_region_id

    def register_region(self, descriptor: RegionDescriptor, set_active: bool = False) -> None:
        self._regions[descriptor.region_id] = descriptor
        if set_active or self._active_region_id is None:
            self._active_region_id = descriptor.region_id

    def get_region(self, region_id: str) -> RegionDescriptor:
        if region_id not in self._regions:
            raise KeyError(f'未注册的区域 ID: {region_id!r}')
        return self._regions[region_id]

    def list_regions(self) -> List[RegionDescriptor]:
        return list(self._regions.values())

    def set_active_region(self, region_id: str) -> RegionDescriptor:
        desc = self.get_region(region_id)
        self._active_region_id = desc.region_id
        return desc

    def get_active_region(self) -> Optional[RegionDescriptor]:
        if self._active_region_id is None:
            return None
        return self._regions.get(self._active_region_id)

    def find_region_for_coord(self, coord: WorldCoord) -> Optional[RegionDescriptor]:
        """根据 WorldCoord 归属查找对应区域（优先精确匹配 region_id 并校验边界）。"""
        direct = self._regions.get(coord.region_id)
        if direct is not None and direct.bounds.contains(coord):
            return direct
        for desc in self._regions.values():
            if desc.bounds.contains(coord):
                return desc
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            'version': 'P2-01',
            'active_region_id': self._active_region_id,
            'regions': [r.to_dict() for r in self._regions.values()],
        }

    def save_to_json(self, path: str | Path) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        return out_path

    @classmethod
    def load_from_json(cls, path: str | Path) -> 'RegionRegistry':
        in_path = Path(path)
        raw = json.loads(in_path.read_text(encoding='utf-8'))
        reg = cls()
        for item in raw.get('regions') or []:
            reg.register_region(RegionDescriptor.from_dict(item), set_active=False)
        active = raw.get('active_region_id')
        if active and active in reg._regions:
            reg.set_active_region(active)
        return reg

    @classmethod
    def from_region_manifest(
        cls,
        manifest_path: str | Path,
        region_id: Optional[str] = None,
        name: Optional[str] = None,
        origin_px: Optional[Tuple[float, float]] = None,
        world_per_px: Optional[float] = None,
    ) -> RegionDescriptor:
        """统一解析现代区域清单（含 origin/world_width/world_height）与历史 routes/_manifest.json。"""
        mpath = Path(manifest_path)
        if not mpath.is_file():
            raise FileNotFoundError(f'区域清单文件不存在: {mpath}')

        raw = json.loads(mpath.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            raise ValueError(f'无效清单格式: {mpath}')

        resolved_rid = str(region_id or raw.get('region_id') or mpath.parent.name or 'wishfield')
        resolved_name = str(name or raw.get('name') or resolved_rid)

        origin_raw = raw.get('origin')
        has_manifest_origin = isinstance(origin_raw, (list, tuple)) and len(origin_raw) >= 2
        has_world_size = (raw.get('world_width') is not None) or (raw.get('world_height') is not None)
        is_modern_manifest = (
            has_manifest_origin
            or has_world_size
            or any(k in raw for k in ('region_id', 'width', 'height', 'file', 'scale_x', 'scale_y'))
        )

        # 仅提取历史子区域名称与标定状态汇总，严禁读取或绑定任何固定路线航点列表
        subregions = sorted({
            str(entry['region']).strip()
            for entry in raw.values()
            if isinstance(entry, dict) and entry.get('region')
        })
        if is_modern_manifest:
            calibrated = bool(raw.get('calibrated', True))
        else:
            calibrated = bool(raw) and all(
                isinstance(entry, dict) and entry.get('status') == 'calibrated'
                for entry in raw.values()
            )

        map_filename = str(raw.get('file') or '_map-frame.png')
        map_img_path = mpath.parent / map_filename
        img_size: Tuple[int, int] = LEGACY_STAR_SEA_SIZE
        img = _read_bgr_image_unicode(map_img_path)
        if img is not None:
            img_size = (int(img.shape[1]), int(img.shape[0]))
        elif raw.get('width') and raw.get('height'):
            try:
                mw, mh = int(raw['width']), int(raw['height'])
                if mw > 0 and mh > 0:
                    img_size = (mw, mh)
            except (TypeError, ValueError):
                pass

        w_px, h_px = float(img_size[0]), float(img_size[1])

        if has_manifest_origin:
            eff_origin = (float(origin_raw[0]), float(origin_raw[1]))
        elif has_world_size:
            eff_origin = (w_px * 0.5, h_px * 0.5)
        elif origin_px is not None:
            eff_origin = (float(origin_px[0]), float(origin_px[1]))
        else:
            eff_origin = LEGACY_STAR_SEA_ORIGIN_PX

        base_scale = float(world_per_px) if world_per_px is not None else 1.0
        scale_x = base_scale
        scale_y = base_scale
        if raw.get('world_width') is not None and w_px > 0.0:
            ww = float(raw['world_width'])
            if ww > 0.0:
                scale_x = ww / w_px
        elif raw.get('scale_x') is not None:
            sx = float(raw['scale_x'])
            if abs(sx) > 1e-12:
                scale_x = sx

        if raw.get('world_height') is not None and h_px > 0.0:
            wh = float(raw['world_height'])
            if wh > 0.0:
                scale_y = wh / h_px
        elif raw.get('scale_y') is not None:
            sy = float(raw['scale_y'])
            if abs(sy) > 1e-12:
                scale_y = sy

        transform = CoordinateTransform.from_linear(
            scale_x=scale_x,
            scale_y=scale_y,
            offset_x=-eff_origin[0] * scale_x,
            offset_y=-eff_origin[1] * scale_y,
        )
        bounds = WorldBounds.from_image_transform(img_size, transform)

        return RegionDescriptor(
            region_id=resolved_rid,
            name=resolved_name,
            base_map_path=str(map_img_path).replace('\\', '/'),
            image_size=img_size,
            bounds=bounds,
            transform=transform,
            minimap_scale=float(raw.get('minimap_scale', 1.0)),
            calibrated=calibrated,
            metadata={
                'source': 'region_manifest_adapter' if is_modern_manifest else 'legacy_manifest_adapter',
                'manifest_file': mpath.name,
                'subregions': subregions,
                'origin_px': [float(eff_origin[0]), float(eff_origin[1])],
                'scale_xy': [float(scale_x), float(scale_y)],
            },
        )

    @classmethod
    def from_legacy_manifest(
        cls,
        manifest_path: str | Path,
        region_id: str = 'wishfield',
        name: str = '星海',
        origin_px: Tuple[float, float] = LEGACY_STAR_SEA_ORIGIN_PX,
        world_per_px: float = 1.0,
    ) -> RegionDescriptor:
        """只读适配历史 routes/_manifest.json 与现代区域清单，生成标准 RegionDescriptor（严禁耦合固定路线节点）。"""
        return cls.from_region_manifest(
            manifest_path=manifest_path,
            region_id=region_id,
            name=name,
            origin_px=origin_px,
            world_per_px=world_per_px,
        )


STAR_SEA = '1f9ecd9878f2376d24b92fbd8673628c08dfb8f5f5f0354742b0060fc21b770e'


def map_fingerprint(image: Path) -> str:
    pixels = cv2.imdecode(np.fromfile(image, dtype=np.uint8), cv2.IMREAD_COLOR) if image.stat().st_size else None
    if pixels is None:
        raise ValueError(f'底图无法解码 {image}')
    return hashlib.sha256(str(pixels.shape).encode() + pixels.tobytes()).hexdigest()


def resolve_region_dir(region_id: str, maps_root: Path, map_dir: Optional[Path] = None, *, simulation=False) -> Path:
    """按指定区域选择底图，禁止缺图时把默认地图当成新区写入数据库。"""
    directory = map_dir if map_dir is not None else maps_root / region_id
    manifest = directory / '_manifest.json'
    image = directory / '_map-frame.png'
    if not manifest.is_file() or not image.is_file():
        raise ValueError(f'区域 {region_id} 缺少底图，请检查 {directory} 下的 _manifest.json 和 _map-frame.png')
    metadata = json.loads(manifest.read_text(encoding='utf-8'))
    if not isinstance(metadata, dict):
        raise ValueError(f'无效的区域清单 {manifest}')
    declared = metadata.get('region_id')
    if declared and declared != region_id:
        raise ValueError(f'底图标注的区域 {declared} 与指定区域 {region_id} 不一致')
    fingerprint = map_fingerprint(image)
    if not simulation:
        for other in maps_root.glob('*/_map-frame.png'):
            if other.parent.name == region_id or other.parent.name == 'raw':
                continue
            try:
                other_fingerprint = map_fingerprint(other)
            except (ValueError, OSError, cv2.error):
                continue
            if fingerprint == other_fingerprint:
                # 内置的心愿原野样图来自星海，只有星海可以使用原图。
                if region_id == 'star_sea' and other.parent.name == 'wishfield' and fingerprint == STAR_SEA:
                    continue
                raise ValueError(f'区域 {region_id} 与 {other.parent.name} 底图重复，禁止实机定位和录像学习')
        if region_id == 'wishfield' and fingerprint == STAR_SEA:
            raise ValueError('心愿原野使用星海样图，请替换底图后再定位')
    return directory
