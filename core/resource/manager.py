"""资源点全生命周期管理器（零 OK-script 依赖，基于 NavDatabase 持久化）。

提供：
  - ResourceStatus  : 资源点状态枚举（AVAILABLE / COLLECTED_COOLDOWN / UNAVAILABLE / INVALID）
  - ResourceManager : 多条件与空间检索、刷新冷却自动恢复、采集/失效状态更新闭环、
                      视觉动态发现与空间去重融合、JSON 双向导入导出
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence
import uuid

from core.contracts import ResourceNode, ResourceStatus, WorldCoord
from core.mapping.coords import world_distance
from core.storage.db import NavDatabase


def _source_priority(source: str) -> int:
    """节点来源可信度分级，用于在融合发现点位时按更高可信来源升级 source。"""
    norm = str(source or '').strip().lower()
    if not norm:
        return 0
    if 'pickup' in norm or 'confirmed' in norm or 'collected' in norm:
        return 4
    if norm in ('manual', 'calibrated', 'verified'):
        return 3
    if 'vision' in norm or 'live' in norm:
        return 2
    if 'video' in norm or 'sighting' in norm:
        return 1
    return 1


def _row_to_node(row: Dict[str, Any]) -> ResourceNode:
    meta = json.loads(row.get('metadata_json') or '{}')
    source = str(meta.get('source', 'manual'))
    last_verified_at = meta.get('last_verified_at')
    coord = WorldCoord(
        region_id=str(row['region_id']),
        x=float(row['x']),
        y=float(row['y']),
        layer=int(meta.get('layer', 0)),
        coord_space=str(meta.get('coord_space', 'world')),
    )
    return ResourceNode(
        node_id=str(row['node_id']),
        material_type=str(row['material_type']),
        coord=coord,
        est_qty=int(row['expected_yield']),
        status=ResourceStatus.normalize(row['status']),
        confidence=float(row['confidence']),
        source=source,
        last_verified_at=str(last_verified_at) if last_verified_at is not None else None,
        metadata=meta,
        z=float(row.get('z', 0.0)),
        respawn_seconds=float(row.get('respawn_seconds', 86400.0)),
        last_collected_at=(
            float(row['last_collected_at']) if row.get('last_collected_at') is not None else None
        ),
        next_available_at=(
            float(row['next_available_at']) if row.get('next_available_at') is not None else None
        ),
        updated_at=float(row.get('updated_at', 0.0)),
    )


def _node_to_row(node: ResourceNode, updated_at: Optional[float] = None) -> Dict[str, Any]:
    meta = dict(node.metadata or {})
    meta.setdefault('source', node.source)
    meta['layer'] = int(node.coord.layer)
    meta['coord_space'] = str(node.coord.coord_space)
    if node.last_verified_at is not None:
        meta['last_verified_at'] = node.last_verified_at
    ts = float(node.updated_at if updated_at is None else updated_at)
    return {
        'node_id': node.node_id,
        'material_type': node.material_type,
        'region_id': node.coord.region_id,
        'x': float(node.coord.x),
        'y': float(node.coord.y),
        'z': float(node.z),
        'expected_yield': int(node.est_qty),
        'status': ResourceStatus.normalize(node.status).value,
        'confidence': float(node.confidence),
        'respawn_seconds': float(node.respawn_seconds),
        'last_collected_at': node.last_collected_at,
        'next_available_at': node.next_available_at,
        'updated_at': ts,
        'metadata_json': json.dumps(meta, ensure_ascii=False),
    }


class ResourceManager:
    """动态资源点数据库管理器（组合 NavDatabase）。"""

    def __init__(self, db: NavDatabase) -> None:
        self._db: NavDatabase = db

    @property
    def db(self) -> NavDatabase:
        return self._db

    # ---------------- 基础 CRUD ----------------

    def upsert_node(
        self,
        node: ResourceNode,
        now_ts: Optional[float] = None,
    ) -> ResourceNode:
        ts = float(time.time() if now_ts is None else now_ts)
        node.updated_at = ts
        self._db.upsert_resource_node(_node_to_row(node, updated_at=ts))
        return node

    def get_node(self, node_id: str) -> Optional[ResourceNode]:
        row = self._db.get_resource_node(node_id)
        return _row_to_node(row) if row is not None else None

    def delete_node(self, node_id: str) -> bool:
        return self._db.delete_resource_node(node_id)

    # ---------------- 多条件与空间检索 ----------------

    def query_nodes(
        self,
        material_types: Optional[Sequence[str]] = None,
        region_id: Optional[str] = None,
        statuses: Optional[Sequence[ResourceStatus | str]] = None,
        center: Optional[WorldCoord] = None,
        max_radius: Optional[float] = None,
        min_confidence: float = 0.0,
        now_ts: Optional[float] = None,
        sort_by: str = 'distance',
    ) -> List[ResourceNode]:
        if max_radius is not None and float(max_radius) < 0.0:
            raise ValueError(f'max_radius 不能为负: {max_radius}')
        if center is not None and region_id is not None and center.region_id != region_id:
            raise ValueError(
                f'查询中心区域与过滤区域不一致: center={center.region_id!r}, region_id={region_id!r}'
            )

        effective_region = region_id if region_id is not None else (
            center.region_id if center is not None else None
        )
        ts = float(time.time() if now_ts is None else now_ts)
        self._db.refresh_expired_cooldowns(ts)

        norm_statuses = (
            [ResourceStatus.normalize(s).value for s in statuses]
            if statuses is not None else None
        )
        min_x = max_x = min_y = max_y = None
        if center is not None and max_radius is not None:
            r = float(max_radius)
            min_x = float(center.x) - r
            max_x = float(center.x) + r
            min_y = float(center.y) - r
            max_y = float(center.y) + r
        rows = self._db.query_resource_nodes(
            material_types=material_types,
            region_id=effective_region,
            statuses=norm_statuses,
            min_confidence=float(min_confidence),
            min_x=min_x,
            max_x=max_x,
            min_y=min_y,
            max_y=max_y,
        )
        nodes = [_row_to_node(r) for r in rows]

        if center is not None:
            scored: List[tuple[float, ResourceNode]] = []
            for n in nodes:
                dist = world_distance(center, n.coord)
                if max_radius is not None and dist > float(max_radius):
                    continue
                scored.append((dist, n))
            if sort_by == 'yield':
                scored.sort(key=lambda item: (-item[1].expected_yield, item[0], item[1].node_id))
            elif sort_by == 'confidence':
                scored.sort(key=lambda item: (-item[1].confidence, item[0], item[1].node_id))
            else:
                scored.sort(key=lambda item: (item[0], -item[1].expected_yield, item[1].node_id))
            return [n for _, n in scored]

        if sort_by == 'yield':
            nodes.sort(key=lambda n: (-n.expected_yield, -n.confidence, n.node_id))
        elif sort_by == 'confidence':
            nodes.sort(key=lambda n: (-n.confidence, -n.expected_yield, n.node_id))
        return nodes

    def query_available_nodes(
        self,
        material_types: Optional[Sequence[str]] = None,
        region_id: Optional[str] = None,
        center: Optional[WorldCoord] = None,
        max_radius: Optional[float] = None,
        min_confidence: float = 0.0,
        now_ts: Optional[float] = None,
        sort_by: str = 'distance',
    ) -> List[ResourceNode]:
        """自动刷新到期冷却点位并按多条件与空间半径检索可用资源点。"""
        return self.query_nodes(
            material_types=material_types,
            region_id=region_id,
            statuses=[ResourceStatus.AVAILABLE],
            center=center,
            max_radius=max_radius,
            min_confidence=min_confidence,
            now_ts=now_ts,
            sort_by=sort_by,
        )

    # ---------------- 采集状态更新闭环 ----------------

    def mark_collected(
        self,
        node_id: str,
        actual_yield: int = 1,
        now_ts: Optional[float] = None,
        respawn_seconds: Optional[float] = None,
        notes: str = '',
    ) -> ResourceNode:
        """标记资源点已采集，进入刷新冷却并记录采集流水。"""
        ts = float(time.time() if now_ts is None else now_ts)
        with self._db.transaction():
            node = self.get_node(node_id)
            if node is None:
                raise KeyError(f'资源点不存在: {node_id!r}')
            cooldown = float(node.respawn_seconds if respawn_seconds is None else respawn_seconds)
            if cooldown < 0.0 or not math.isfinite(cooldown):
                raise ValueError(f'respawn_seconds 必须为非负有限数: {cooldown}')
            node.respawn_seconds = cooldown
            node.status = ResourceStatus.COLLECTED_COOLDOWN
            node.last_collected_at = ts
            node.next_available_at = ts + cooldown
            node.updated_at = ts
            self._db.upsert_resource_node(_node_to_row(node, updated_at=ts))
            self._db.add_collection_log(
                node_id=node.node_id,
                material_type=node.material_type,
                actual_yield=int(actual_yield),
                success=True,
                timestamp=ts,
                notes=notes,
            )
        return node

    def mark_unavailable(
        self,
        node_id: str,
        reason: str,
        now_ts: Optional[float] = None,
        retry_after_sec: float = 300.0,
    ) -> ResourceNode:
        """到达目标后发现点位已被采或缺失时立即屏蔽，驱动规划器重选下一目标。"""
        ts = float(time.time() if now_ts is None else now_ts)
        retry = float(retry_after_sec)
        if retry < 0.0 or not math.isfinite(retry):
            raise ValueError(f'retry_after_sec 必须为非负有限数: {retry_after_sec}')
        with self._db.transaction():
            node = self.get_node(node_id)
            if node is None:
                raise KeyError(f'资源点不存在: {node_id!r}')
            node.status = ResourceStatus.UNAVAILABLE
            node.next_available_at = (ts + retry) if retry > 0.0 else None
            node.updated_at = ts
            node.metadata = dict(node.metadata)
            node.metadata['last_unavailable_reason'] = str(reason)
            self._db.upsert_resource_node(_node_to_row(node, updated_at=ts))
            self._db.add_collection_log(
                node_id=node.node_id,
                material_type=node.material_type,
                actual_yield=0,
                success=False,
                timestamp=ts,
                notes=f'unavailable:{reason}',
            )
        return node

    def mark_invalid(
        self,
        node_id: str,
        reason: str,
        now_ts: Optional[float] = None,
    ) -> ResourceNode:
        """将确认错误/永久失效的点位标记为 INVALID。"""
        ts = float(time.time() if now_ts is None else now_ts)
        with self._db.transaction():
            node = self.get_node(node_id)
            if node is None:
                raise KeyError(f'资源点不存在: {node_id!r}')
            node.status = ResourceStatus.INVALID
            node.next_available_at = None
            node.updated_at = ts
            node.metadata = dict(node.metadata)
            node.metadata['invalid_reason'] = str(reason)
            self._db.upsert_resource_node(_node_to_row(node, updated_at=ts))
        return node

    # ---------------- 动态发现与空间去重 ----------------

    def report_discovered_node(
        self,
        material_type: str,
        coord: WorldCoord,
        confidence: float,
        merge_radius: float = 3.0,
        expected_yield: int = 1,
        respawn_seconds: float = 86400.0,
        z: float = 0.0,
        source: str = 'vision',
        now_ts: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ResourceNode:
        """视觉实时发现资源点：merge_radius 内存在同类型节点则融合更新，否则新建入库。"""
        conf = max(0.0, min(1.0, float(confidence)))
        radius = float(merge_radius)
        if radius < 0.0 or not math.isfinite(radius):
            raise ValueError(f'merge_radius 必须为非负有限数: {merge_radius}')
        ts = float(time.time() if now_ts is None else now_ts)

        with self._db.transaction():
            existing_rows = self._db.query_resource_nodes(
                material_types=[material_type],
                region_id=coord.region_id,
                min_x=float(coord.x) - radius,
                max_x=float(coord.x) + radius,
                min_y=float(coord.y) - radius,
                max_y=float(coord.y) + radius,
            )
            nearest_node: Optional[ResourceNode] = None
            nearest_dist: float = math.inf
            for r in existing_rows:
                cand = _row_to_node(r)
                if cand.status == ResourceStatus.INVALID:
                    continue
                dist = world_distance(coord, cand.coord)
                if dist <= radius and dist < nearest_dist:
                    nearest_dist = dist
                    nearest_node = cand

            if nearest_node is not None:
                prev_conf = float(nearest_node.confidence)
                obs_count = int(nearest_node.metadata.get('observations', 1))
                w_old = max(0.05, prev_conf * obs_count)
                w_new = max(0.05, conf)
                w_sum = w_old + w_new
                fused_x = (nearest_node.coord.x * w_old + float(coord.x) * w_new) / w_sum
                fused_y = (nearest_node.coord.y * w_old + float(coord.y) * w_new) / w_sum
                fused_z = (nearest_node.z * w_old + float(z) * w_new) / w_sum

                # 多次观测融合提升置信度（有上限 1.0）
                base_conf = max(prev_conf, conf)
                fused_conf = min(1.0, base_conf + 0.1 * conf * (1.0 - base_conf))

                incoming_source = str((metadata or {}).get('source') or source or '').strip()
                prev_source = str(nearest_node.source or nearest_node.metadata.get('source') or '').strip()
                in_prio = _source_priority(incoming_source)
                prev_prio = _source_priority(prev_source)
                chosen_source = prev_source
                if incoming_source and (
                    in_prio > prev_prio
                    or (in_prio == prev_prio and conf > prev_conf)
                    or not prev_source
                ):
                    chosen_source = incoming_source

                nearest_node.coord = WorldCoord(
                    region_id=coord.region_id,
                    x=fused_x,
                    y=fused_y,
                    layer=coord.layer,
                    coord_space=coord.coord_space,
                )
                nearest_node.z = fused_z
                nearest_node.confidence = fused_conf
                nearest_node.est_qty = max(int(nearest_node.est_qty), int(expected_yield))
                nearest_node.updated_at = ts
                nearest_node.source = chosen_source
                merged_meta = dict(nearest_node.metadata)
                if metadata:
                    merged_meta.update(metadata)
                if chosen_source:
                    merged_meta['source'] = chosen_source
                merged_meta['observations'] = obs_count + 1
                merged_meta['last_merge_distance'] = nearest_dist
                nearest_node.metadata = merged_meta
                self._db.upsert_resource_node(_node_to_row(nearest_node, updated_at=ts))
                return nearest_node

            node_id = f'{coord.region_id}:{material_type}:{uuid.uuid4().hex[:10]}'
            init_meta = dict(metadata or {})
            init_meta.setdefault('source', source)
            init_meta['observations'] = 1
            new_node = ResourceNode(
                node_id=node_id,
                material_type=str(material_type),
                coord=coord,
                est_qty=int(expected_yield),
                status=ResourceStatus.AVAILABLE,
                confidence=conf,
                source=source,
                metadata=init_meta,
                z=float(z),
                respawn_seconds=float(respawn_seconds),
                updated_at=ts,
            )
            self._db.upsert_resource_node(_node_to_row(new_node, updated_at=ts))
            return new_node

    # ---------------- JSON 双向同步 ----------------

    def export_to_json(
        self,
        json_path: str | Path,
        region_id: Optional[str] = None,
    ) -> Path:
        rows = self._db.query_resource_nodes(region_id=region_id)
        items: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item['metadata'] = json.loads(item.pop('metadata_json', '{}') or '{}')
            items.append(item)
        payload = {
            'schema_version': self._db.schema_version,
            'region_id': region_id,
            'nodes': items,
        }
        out_path = Path(json_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        return out_path

    def import_from_json(
        self,
        json_path: str | Path,
        overwrite: bool = False,
    ) -> int:
        raw = json.loads(Path(json_path).read_text(encoding='utf-8'))
        nodes_list = raw.get('nodes', []) if isinstance(raw, dict) else raw
        if not isinstance(nodes_list, list):
            raise ValueError(f'JSON 资源文件格式无效: {json_path}')

        to_write: List[Dict[str, Any]] = []
        with self._db.transaction():
            for item in nodes_list:
                nid = str(item['node_id'])
                if not overwrite and self._db.get_resource_node(nid) is not None:
                    continue
                row = dict(item)
                row['status'] = ResourceStatus.normalize(row.get('status', 'AVAILABLE')).value
                if 'metadata' in row and 'metadata_json' not in row:
                    row['metadata_json'] = json.dumps(row['metadata'] or {}, ensure_ascii=False)
                to_write.append(row)
            return self._db.upsert_resource_nodes(to_write)
