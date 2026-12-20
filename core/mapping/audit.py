"""仅检查本地地图资产的内部一致性，不打开数据库或运行任务。"""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np

from core.contracts import WorldCoord
from core.mapping.region import STAR_SEA, RegionDescriptor, RegionRegistry, map_fingerprint
from core.mapping.waypoints import WaypointGraph


def _object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'JSON 字段重复：{key}')
        result[key] = value
    return result


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_object)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f'{path.name} 读取失败：{exc}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'{path.name} 必须是 JSON 对象')
    return data


def _number(value: object) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def _pair(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_number(x) for x in value)


def inspect_map(folder: Path) -> tuple[RegionDescriptor, dict[str, WorldCoord], str]:
    """校验实际会读到的 PNG、坐标变换及可选站点文件，兼容旧分段清单。"""
    manifest = folder / '_manifest.json'
    meta = _load(manifest)
    if not meta:
        raise ValueError('区域清单为空')
    if meta.get('region_id', folder.name) != folder.name:
        raise ValueError('清单 region_id 与目录名不一致')
    if meta.get('file', '_map-frame.png') != '_map-frame.png':
        raise ValueError('清单 file 与导航底图 _map-frame.png 不一致')
    if 'origin' in meta and not _pair(meta['origin']):
        raise ValueError('origin 需要两个有限数值')
    for key in ('world_width', 'world_height', 'minimap_scale', 'scale_x', 'scale_y'):
        if key in meta:
            value = meta[key]
            if not _number(value) or (abs(value) <= 1e-12 if key.startswith('scale_') else value <= 0):
                raise ValueError(f'{key} 无效')
    if not any(key in meta for key in ('region_id', 'file', 'origin', 'width', 'height',
                                       'world_width', 'world_height', 'scale_x', 'scale_y')):
        if not all(isinstance(item, dict) and item.get('region') for item in meta.values()):
            raise ValueError('无法识别区域清单格式')

    image = folder / '_map-frame.png'
    if not image.is_file():
        raise ValueError('缺少 _map-frame.png')
    with image.open('rb') as stream:
        if stream.read(8) != b'\x89PNG\r\n\x1a\n':
            raise ValueError('底图不是 PNG')
    fingerprint = map_fingerprint(image)
    region = RegionRegistry.from_region_manifest(manifest, region_id=folder.name)
    width, height = region.image_size
    for key, size in zip(('width', 'height'), region.image_size):
        if key in meta and (type(meta[key]) is not int or meta[key] != size):
            raise ValueError(f'清单 {key} 与实际底图尺寸 {size} 不一致')
    corners = np.array([[0, 0], [width, 0], [0, height], [width, height]], dtype=float)
    world = region.transform.batch_pixel_to_world(corners)
    if not np.allclose(region.transform.batch_world_to_pixel(world), corners, atol=1e-6, rtol=0):
        raise ValueError('底图坐标变换往返误差过大')

    station_file = folder / '_stations.json'
    if not station_file.exists():
        return region, {}, fingerprint
    for name, point in _load(station_file).items():
        if isinstance(point, dict):
            if 'layer' in point and type(point['layer']) is not int:
                raise ValueError(f'站点 {name!r} 层级无效')
            cost = point.get('teleport_cost_sec', 0)
            if not _number(cost) or cost < 0:
                raise ValueError(f'站点 {name!r} 耗时无效')
            keys = ('x', 'y') if 'x' in point and 'y' in point else ('px', 'py')
            point = [point.get(k) for k in keys]
        if not name.strip() or not _pair(point):
            raise ValueError(f'站点 {name!r} 需要名称和两个有限坐标')
    # 与导航读取相同，支持世界坐标和像素坐标两类站点。
    graph = WaypointGraph.from_legacy_stations(station_file, region)
    stations = {node.name: node.coord for node in graph.list_nodes()}
    for name, coord in stations.items():
        px, py = region.transform.world_to_pixel(coord)
        if not (0 <= px < width and 0 <= py < height):
            raise ValueError(f'站点 {name!r} 超出底图范围')
    return region, stations, fingerprint


def _check_resources(path: Path, regions: dict[str, RegionDescriptor], fallback: str) -> dict:
    """只校验显式传入的点位 JSON。避免导入遇到坏记录后静默保留部分数据。"""
    raw = _load(path)
    if raw.get('schema_version', 'learned_world_v1') != 'learned_world_v1':
        raise ValueError('不支持的资源点格式，预期 learned_world_v1')
    items = raw.get('resources')
    if not isinstance(items, list):
        raise ValueError('缺少 resources 数组')
    seen, valid, issues = set(), {}, []
    failed = 0
    for i, item in enumerate(items):
        try:
            if not isinstance(item, dict):
                raise ValueError('应为对象')
            for key in ('node_id', 'material_type'):
                if not isinstance(item.get(key), str) or not item[key].strip():
                    raise ValueError(f'{key} 不能为空')
            node_id = item['node_id']
            if node_id in seen:
                raise ValueError(f'重复 node_id：{node_id}')
            seen.add(node_id)
            region_id = item.get('region_id', fallback)
            if not isinstance(region_id, str) or region_id not in regions:
                raise ValueError('区域不存在或底图校验失败')
            region = regions[region_id]
            x, y = item.get('x'), item.get('y')
            if not _number(x) or not _number(y):
                raise ValueError('坐标必须为有限数值')
            px, py = region.transform.world_to_pixel(WorldCoord(region_id, x, y))
            width, height = region.image_size
            if not (0 <= px < width and 0 <= py < height):
                raise ValueError(f'坐标超出 {region_id} 底图范围')
            qty, confidence = item.get('est_qty', 1), item.get('confidence', 0.85)
            if type(qty) is not int or not 1 <= qty < 2**63:
                raise ValueError('est_qty 必须为正整数且在存储范围内')
            if not _number(confidence) or not 0 <= confidence <= 1:
                raise ValueError('confidence 必须在 0 至 1 之间')
            valid[region_id] = valid.get(region_id, 0) + 1
        except (ValueError, OverflowError) as exc:
            failed += 1
            if failed <= 20:
                issues.append(f'resources[{i}] · {exc}')
    return {'total': len(items), 'invalid': failed, 'valid_by_region': valid, 'issues': issues}


def audit_maps(root: Path, points: Path | None = None, *, fallback: str = 'wishfield') -> dict:
    """按区域报告错误。仓库自带的两份星海图例外，仅允许重复样图用于演练。"""
    records, errors, warnings = [], [], []
    regions: dict[str, RegionDescriptor] = {}
    fingerprints: dict[str, list[str]] = {}
    try:
        folders = sorted(p for p in root.iterdir() if p.is_dir() and p.name != 'raw')
        if not folders:
            errors.append('地图根目录没有可检查的区域')
    except OSError as exc:
        folders = []
        errors.append(str(exc))
    for folder in folders:
        try:
            region, stations, digest = inspect_map(folder)
        except (OSError, ValueError, OverflowError, cv2.error, np.linalg.LinAlgError) as exc:
            errors.append(f'{folder.name} · {exc}')
            continue
        regions[folder.name] = region
        fingerprints.setdefault(digest, []).append(folder.name)
        placeholder = digest == STAR_SEA and folder.name == 'wishfield'
        if placeholder:
            warnings.append('wishfield 使用星海样图，仅供离线模拟')
        records.append({
            'region': folder.name, 'size': list(region.image_size),
            'stations': len(stations), 'pixel_sha256': digest, 'placeholder': placeholder,
        })
    for digest, names in fingerprints.items():
        if len(names) > 1 and not (digest == STAR_SEA and names == ['star_sea', 'wishfield']):
            errors.append('重复底图：' + '、'.join(names))
    report = {'maps': records, 'warnings': warnings, 'errors': errors}
    if points is not None:
        try:
            stats = _check_resources(points, regions, fallback)
            report['resources'] = stats
            if stats['invalid']:
                errors.append(f"发现 {stats['invalid']} 个无效资源点，详见 resources.issues（最多 20 条）")
            if not stats['total']:
                warnings.append('资源点列表为空')
        except ValueError as exc:
            errors.append(str(exc))
    return {'ok': not errors, **report}
