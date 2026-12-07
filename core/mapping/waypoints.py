"""传送点（流转之柱）与区域拓扑路网（零 OK-script 依赖，严禁耦合固定采集顺序）。

提供：
  - WaypointNode  : 传送点/路口节点（含解锁状态与传送时间代价）
  - WaypointEdge  : 节点间拓扑边（支持单向与双向）
  - WaypointGraph : 增删改查、按区域与解锁态筛选、最近传送点查询、
                    routes/_stations.json 只读适配器与 JSON 持久化
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.contracts import WorldCoord
from core.mapping.coords import world_distance
from core.mapping.region import RegionDescriptor


@dataclass
class WaypointNode:
    """地图导航拓扑节点（流转之柱 / 路口 / 地标）。"""

    waypoint_id: str
    name: str
    region_id: str
    coord: WorldCoord
    kind: str = 'teleport_pillar'
    unlocked: bool = True
    teleport_cost_sec: float = 4.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.waypoint_id or not str(self.waypoint_id).strip():
            raise ValueError('waypoint_id 不能为空')
        if self.coord.region_id != self.region_id:
            raise ValueError(
                f'WaypointNode 区域不一致: region_id={self.region_id!r}, '
                f'coord.region_id={self.coord.region_id!r}'
            )
        if not math.isfinite(float(self.teleport_cost_sec)) or float(self.teleport_cost_sec) < 0.0:
            raise ValueError(f'teleport_cost_sec 必须为非负有限数: {self.teleport_cost_sec}')

    def to_dict(self) -> Dict[str, Any]:
        return {
            'waypoint_id': self.waypoint_id,
            'name': self.name,
            'region_id': self.region_id,
            'coord': {
                'region_id': self.coord.region_id,
                'x': float(self.coord.x),
                'y': float(self.coord.y),
                'layer': int(self.coord.layer),
                'coord_space': self.coord.coord_space,
            },
            'kind': self.kind,
            'unlocked': bool(self.unlocked),
            'teleport_cost_sec': float(self.teleport_cost_sec),
            'metadata': dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'WaypointNode':
        c = data['coord']
        coord = WorldCoord(
            region_id=str(c['region_id']),
            x=float(c['x']),
            y=float(c['y']),
            layer=int(c.get('layer', 0)),
            coord_space=str(c.get('coord_space', 'world')),
        )
        return cls(
            waypoint_id=str(data['waypoint_id']),
            name=str(data.get('name') or data['waypoint_id']),
            region_id=str(data['region_id']),
            coord=coord,
            kind=str(data.get('kind', 'teleport_pillar')),
            unlocked=bool(data.get('unlocked', True)),
            teleport_cost_sec=float(data.get('teleport_cost_sec', 4.0)),
            metadata=dict(data.get('metadata') or {}),
        )


@dataclass(frozen=True)
class WaypointEdge:
    """导航拓扑图中的有向/双向连接边。"""

    src_id: str
    dst_id: str
    distance_world: float
    traversal_cost: float
    bidirectional: bool = True

    def __post_init__(self) -> None:
        if not self.src_id or not self.dst_id:
            raise ValueError('边的起终点 waypoint_id 不能为空')
        if self.src_id == self.dst_id:
            raise ValueError(f'不允许自环边: {self.src_id!r}')
        if not math.isfinite(float(self.distance_world)) or float(self.distance_world) < 0.0:
            raise ValueError(f'distance_world 必须为非负有限数: {self.distance_world}')
        if not math.isfinite(float(self.traversal_cost)) or float(self.traversal_cost) < 0.0:
            raise ValueError(f'traversal_cost 必须为非负有限数: {self.traversal_cost}')

    def to_dict(self) -> Dict[str, Any]:
        return {
            'src_id': self.src_id,
            'dst_id': self.dst_id,
            'distance_world': float(self.distance_world),
            'traversal_cost': float(self.traversal_cost),
            'bidirectional': bool(self.bidirectional),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'WaypointEdge':
        return cls(
            src_id=str(data['src_id']),
            dst_id=str(data['dst_id']),
            distance_world=float(data['distance_world']),
            traversal_cost=float(data['traversal_cost']),
            bidirectional=bool(data.get('bidirectional', True)),
        )


class WaypointGraph:
    """多区域传送点与拓扑路网管理器。"""

    def __init__(self) -> None:
        self._nodes: Dict[str, WaypointNode] = {}
        self._edges: List[WaypointEdge] = []

    def __len__(self) -> int:
        return len(self._nodes)

    # ---------------- 节点管理 ----------------

    def add_node(self, node: WaypointNode, overwrite: bool = True) -> None:
        if not overwrite and node.waypoint_id in self._nodes:
            raise ValueError(f'节点已存在: {node.waypoint_id!r}')
        self._nodes[node.waypoint_id] = node

    def get_node(self, waypoint_id: str) -> Optional[WaypointNode]:
        return self._nodes.get(waypoint_id)

    def remove_node(self, waypoint_id: str) -> bool:
        if waypoint_id not in self._nodes:
            return False
        del self._nodes[waypoint_id]
        self._edges = [
            e for e in self._edges
            if e.src_id != waypoint_id and e.dst_id != waypoint_id
        ]
        return True

    def list_nodes(
        self,
        region_id: Optional[str] = None,
        kind: Optional[str] = None,
        only_unlocked: bool = True,
    ) -> List[WaypointNode]:
        out: List[WaypointNode] = []
        for node in self._nodes.values():
            if region_id is not None and node.region_id != region_id:
                continue
            if kind is not None and node.kind != kind:
                continue
            if only_unlocked and not node.unlocked:
                continue
            out.append(node)
        return out

    # ---------------- 边管理 ----------------

    def add_edge(self, edge: WaypointEdge) -> None:
        src = self._nodes.get(edge.src_id)
        dst = self._nodes.get(edge.dst_id)
        if src is None or dst is None:
            raise KeyError(f'添加边失败，节点不存在: src={edge.src_id!r}, dst={edge.dst_id!r}')
        if src.region_id != dst.region_id:
            raise ValueError(
                f'禁止在跨区域节点间建立普通路网边: {src.region_id!r} -> {dst.region_id!r}'
            )
        # 若已存在同起终点边则替换，保持无重复
        self._edges = [
            e for e in self._edges
            if not (e.src_id == edge.src_id and e.dst_id == edge.dst_id)
        ]
        self._edges.append(edge)

    def remove_edge(self, src_id: str, dst_id: str, bidirectional: bool = True) -> int:
        before = len(self._edges)
        kept: List[WaypointEdge] = []
        for e in self._edges:
            match_fwd = (e.src_id == src_id and e.dst_id == dst_id)
            match_rev = bidirectional and (e.src_id == dst_id and e.dst_id == src_id)
            if not (match_fwd or match_rev):
                kept.append(e)
        self._edges = kept
        return before - len(self._edges)

    def list_edges(self, region_id: Optional[str] = None) -> List[WaypointEdge]:
        if region_id is None:
            return list(self._edges)
        out: List[WaypointEdge] = []
        for e in self._edges:
            src = self._nodes.get(e.src_id)
            if src is not None and src.region_id == region_id:
                out.append(e)
        return out

    def get_neighbors(
        self,
        waypoint_id: str,
        only_unlocked: bool = True,
    ) -> List[Tuple[WaypointNode, WaypointEdge]]:
        if waypoint_id not in self._nodes:
            return []
        result: List[Tuple[WaypointNode, WaypointEdge]] = []
        for e in self._edges:
            target_id: Optional[str] = None
            if e.src_id == waypoint_id:
                target_id = e.dst_id
            elif e.bidirectional and e.dst_id == waypoint_id:
                target_id = e.src_id
            if target_id is None:
                continue
            target = self._nodes.get(target_id)
            if target is None:
                continue
            if only_unlocked and not target.unlocked:
                continue
            result.append((target, e))
        return result

    # ---------------- 最近传送点查询 ----------------

    def find_nearest_teleport(
        self,
        coord: WorldCoord,
        max_distance: Optional[float] = None,
        kind: str = 'teleport_pillar',
    ) -> Optional[Tuple[WaypointNode, float]]:
        """查找同一区域内距离给定世界坐标最近的已解锁传送点及距离。"""
        if max_distance is not None and float(max_distance) < 0.0:
            raise ValueError(f'max_distance 不能为负: {max_distance}')

        best_node: Optional[WaypointNode] = None
        best_dist: float = math.inf
        for node in self._nodes.values():
            if node.region_id != coord.region_id:
                continue
            if not node.unlocked:
                continue
            if kind and node.kind != kind:
                continue
            dist = world_distance(coord, node.coord)
            if max_distance is not None and dist > float(max_distance):
                continue
            if dist < best_dist:
                best_dist = dist
                best_node = node
        if best_node is None:
            return None
        return best_node, best_dist

    # ---------------- 旧站台只读适配 ----------------

    @classmethod
    def from_legacy_stations(
        cls,
        stations_path: str | Path,
        region: RegionDescriptor,
        teleport_cost_sec: float = 4.0,
    ) -> 'WaypointGraph':
        """只读适配既有 routes/_stations.json 为独立传送点集合（严禁绑定任何固定采集顺序）。"""
        path = Path(stations_path)
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            raise ValueError(f'stations JSON 必须为对象映射: {path}')

        graph = cls()
        for station_name in sorted(raw.keys()):
            val = raw[station_name]
            unlocked = True
            cost_sec = float(teleport_cost_sec)
            if isinstance(val, (list, tuple)) and len(val) >= 2:
                coord = WorldCoord(
                    region_id=region.region_id,
                    x=float(val[0]),
                    y=float(val[1]),
                    layer=0,
                    coord_space='world',
                )
            elif isinstance(val, dict):
                if 'x' in val and 'y' in val:
                    coord = WorldCoord(
                        region_id=region.region_id,
                        x=float(val['x']),
                        y=float(val['y']),
                        layer=int(val.get('layer', 0)),
                        coord_space='world',
                    )
                elif 'px' in val and 'py' in val:
                    coord = region.transform.pixel_to_world(
                        float(val['px']),
                        float(val['py']),
                        region_id=region.region_id,
                    )
                else:
                    raise ValueError(f'无法解析站台坐标: {station_name!r} -> {val!r}')
                unlocked = bool(val.get('unlocked', True))
                cost_sec = float(val.get('teleport_cost_sec', teleport_cost_sec))
            else:
                raise ValueError(f'不支持的站台格式: {station_name!r} -> {val!r}')

            node = WaypointNode(
                waypoint_id=f'{region.region_id}:station:{station_name}',
                name=str(station_name),
                region_id=region.region_id,
                coord=coord,
                kind='teleport_pillar',
                unlocked=unlocked,
                teleport_cost_sec=cost_sec,
                metadata={'source': 'legacy_stations_adapter', 'file': path.name},
            )
            graph.add_node(node)
        return graph

    # ---------------- 序列化与持久化 ----------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            'nodes': [n.to_dict() for n in self._nodes.values()],
            'edges': [e.to_dict() for e in self._edges],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'WaypointGraph':
        graph = cls()
        for item in data.get('nodes', []):
            graph.add_node(WaypointNode.from_dict(item))
        for item in data.get('edges', []):
            graph.add_edge(WaypointEdge.from_dict(item))
        return graph

    def save_to_json(self, path: str | Path) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        return out_path

    @classmethod
    def load_from_json(cls, path: str | Path) -> 'WaypointGraph':
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return cls.from_dict(data)
