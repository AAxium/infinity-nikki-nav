"""历史路线数据去序迁移工具（零 OK-script 依赖）。

从既有 `routes/_manifest.json`、`routes/_stations.json` 与 `routes/P1.json`–`P8.json`
提取多区域元数据、传送点拓扑与独立资源点种子数据：
  - 彻底剥离所有固定路径顺序字段（严禁保留 waypoint_index / step_order / next_node / leg_index 等）
  - 对采集点位执行空间去重（merge_radius 内合并同类型资源点）
  - 仅在显式指定输出路径时写入 JSON 与可选 SQLite NavDatabase，默认不向仓库写入任何文件
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import ResourceNode, ResourceStatus, WorldCoord  # noqa: E402
from core.mapping import RegionRegistry, WaypointGraph  # noqa: E402
from core.resource import ResourceManager  # noqa: E402
from core.storage import NavDatabase  # noqa: E402

FORBIDDEN_ORDER_KEYS = {
    'waypoint_index',
    'step_order',
    'next_node',
    'prev_node',
    'leg_index',
    'route_order',
    'route_sequence',
    'sequence_index',
}


def _infer_material_type(label: str, hint: str) -> str:
    text = f'{label} {hint}'
    if any(k in text for k in ('星之魄', '结晶', '星光')):
        return 'starlight_crystal'
    if any(k in text for k in ('微尘', '星尘')):
        return 'stardust'
    return 'stardust'


def _spatial_node_id(region_id: str, material_type: str, x: float, y: float) -> str:
    """生成仅依赖空间位置与材料类型的稳定无序 ID（不含任何路线序号）。"""
    key = f'{region_id}:{material_type}:{round(x, 1):.1f}:{round(y, 1):.1f}'
    digest = hashlib.sha1(key.encode('utf-8')).hexdigest()[:10]
    return f'{region_id}:{material_type}:{digest}'


def extract_legacy_seed(
    routes_dir: str | Path,
    region_id: str = 'wishfield',
    merge_radius: float = 3.0,
) -> Dict[str, Any]:
    """从既有 routes/ 目录提取去序后的区域、传送点与独立资源点种子数据。"""
    base_dir = Path(routes_dir)
    manifest_path = base_dir / '_manifest.json'
    stations_path = base_dir / '_stations.json'

    region = RegionRegistry.from_legacy_manifest(manifest_path, region_id=region_id)
    registry = RegionRegistry()
    registry.register_region(region, set_active=True)

    waypoint_graph = WaypointGraph.from_legacy_stations(stations_path, region=region)

    route_files = sorted(base_dir.glob('P*.json'))
    raw_collect_points = 0
    now_ts = float(time.time())

    with NavDatabase(':memory:') as mem_db:
        mgr = ResourceManager(mem_db)
        for route_file in route_files:
            data = json.loads(route_file.read_text(encoding='utf-8'))
            subregion = str(data.get('region') or '').strip()
            legs = data.get('legs') or []
            for leg in legs:
                if not isinstance(leg, dict):
                    continue
                if str(leg.get('action') or '').strip().lower() != 'collect':
                    continue
                at = leg.get('at')
                if not isinstance(at, (list, tuple)) or len(at) < 2:
                    continue
                raw_collect_points += 1
                label = str(leg.get('label') or '').strip()
                hint = str(leg.get('hint') or '').strip()
                material_type = _infer_material_type(label, hint)
                coord = WorldCoord(
                    region_id=region.region_id,
                    x=float(at[0]),
                    y=float(at[1]),
                    layer=0,
                    coord_space='world',
                )
                meta: Dict[str, Any] = {'source': 'legacy_route_migration'}
                if subregion:
                    meta['subregion'] = subregion
                if label:
                    meta['label'] = label
                mgr.report_discovered_node(
                    material_type=material_type,
                    coord=coord,
                    confidence=0.85,
                    merge_radius=float(merge_radius),
                    expected_yield=1,
                    respawn_seconds=86400.0,
                    source='legacy_route_migration',
                    now_ts=now_ts,
                    metadata=meta,
                )

        # 按空间坐标确定性重赋无序 node_id，确保彻底无任何路线顺序痕迹
        dedup_raw = mgr.query_nodes(region_id=region.region_id, now_ts=now_ts)
        dedup_raw.sort(key=lambda n: (n.material_type, round(n.coord.x, 2), round(n.coord.y, 2)))

        resources: List[ResourceNode] = []
        used_ids: set[str] = set()
        for n in dedup_raw:
            nid = _spatial_node_id(n.region_id, n.material_type, n.coord.x, n.coord.y)
            suffix = 1
            while nid in used_ids:
                nid = f'{nid}_{suffix}'
                suffix += 1
            used_ids.add(nid)
            clean_meta = {
                k: v for k, v in dict(n.metadata).items()
                if k not in FORBIDDEN_ORDER_KEYS
            }
            resources.append(
                ResourceNode(
                    node_id=nid,
                    material_type=n.material_type,
                    coord=n.coord,
                    est_qty=n.est_qty,
                    status=ResourceStatus.AVAILABLE,
                    confidence=n.confidence,
                    source='legacy_route_migration',
                    metadata=clean_meta,
                    z=n.z,
                    respawn_seconds=n.respawn_seconds,
                    updated_at=now_ts,
                )
            )

    stats = {
        'regions_count': len(registry.list_regions()),
        'waypoints_count': len(waypoint_graph),
        'route_files_scanned': len(route_files),
        'raw_collect_points': raw_collect_points,
        'deduplicated_resources': len(resources),
        'merged_duplicates': raw_collect_points - len(resources),
    }
    return {
        'region_registry': registry,
        'waypoint_graph': waypoint_graph,
        'resources': resources,
        'stats': stats,
    }


def seed_database_and_json(
    routes_dir: str | Path,
    output_dir: str | Path,
    db_path: str | Path | None = None,
    region_id: str = 'wishfield',
    merge_radius: float = 3.0,
) -> Dict[str, Any]:
    """将去序后的区域、传送点与资源种子导出至独立 JSON 与可选 SQLite 数据库。"""
    extracted = extract_legacy_seed(
        routes_dir=routes_dir,
        region_id=region_id,
        merge_radius=merge_radius,
    )
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    regions_json = extracted['region_registry'].save_to_json(out_dir / 'regions.json')
    waypoints_json = extracted['waypoint_graph'].save_to_json(out_dir / 'waypoints.json')

    resources_json = out_dir / 'resources_seed.json'
    target_db_path: str | Path = ':memory:' if db_path is None else Path(db_path)
    with NavDatabase(target_db_path) as db:
        mgr = ResourceManager(db)
        for node in extracted['resources']:
            mgr.upsert_node(node, now_ts=node.updated_at)
        mgr.export_to_json(resources_json, region_id=region_id)

    return {
        'regions_json': str(regions_json),
        'waypoints_json': str(waypoints_json),
        'resources_json': str(resources_json),
        'db_path': str(db_path) if db_path is not None else None,
        'stats': extracted['stats'],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description='将历史 routes/ 去序迁移为独立多区域地图与资源库种子数据（零 ok 依赖）',
    )
    parser.add_argument('--routes-dir', default='routes', help='既有 routes 目录路径')
    parser.add_argument('--output-dir', required=True, help='输出 JSON 目录（必填，防止污染仓库根目录）')
    parser.add_argument('--db-path', default=None, help='可选：输出 SQLite 数据库文件路径')
    parser.add_argument('--region-id', default='wishfield', help='目标区域 ID')
    parser.add_argument('--merge-radius', type=float, default=3.0, help='空间去重合并半径')
    args = parser.parse_args(argv)

    result = seed_database_and_json(
        routes_dir=args.routes_dir,
        output_dir=args.output_dir,
        db_path=args.db_path,
        region_id=args.region_id,
        merge_radius=args.merge_radius,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
