"""学习点位叠图可视化、离群假点审计与安全清洗工具（零 OK-script / PySide6 / pynput 依赖）。

功能：
  1. 读取 data/nav.db（或 --json data/learned_world.json 回退）与 maps/<region>/{_map-frame.png,_manifest.json}；
  2. 通过 core/mapping/coords.py 将 ROAD 通行走廊与学习到的资源点投影绘制到底图原图上：
     - 绿色：高置信多次观测正常点
     - 黄色：单次/低观测正常点
     - 红色：命中的异常/离群/重复/低纹理候选点
     - 节点旁标注短 ID（node_id 哈希段前 4 位）
     - 导出 cache/map_audit/<region>_overlay.png 与拼合总览图 cache/map_audit/overview_6regions.png
  3. 四类自动异常体检规则并输出 cache/map_audit/audit_report.json：
     - out_of_bounds：投影像素越界或落在底图边缘 2% 边框内
     - isolated_from_road：距最近 ROAD 栅格（无栅格数据时回退至同区最近邻节点）超过阈值（默认 25.0）且 observations <= 2
     - near_duplicate：同区域内彼此距离小于 4.5 世界单位的疑似未合并重复点
     - low_texture_surface：底图邻域灰度局部方差极低（疑似水面/纯色空白区）
  4. 默认只读（--prune-dry-run）；仅当显式传入 --apply-prune 时，先使用 SQLite 原子备份至
     cache/map_audit/nav.db.bak.<timestamp>，再清洗越界/孤立假点并同步更新 learned_world.json。
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import sqlite3
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.contracts import WorldCoord  # noqa: E402
from core.mapping.coords import CoordinateTransform  # noqa: E402
from core.mapping.region import RegionRegistry  # noqa: E402
from core.mapping.terrain import TerrainType  # noqa: E402


@dataclass(frozen=True)
class AuditConfig:
    """叠图与异常审计阈值配置。"""

    border_margin_ratio: float = 0.02
    isolated_distance_world: float = 25.0
    isolated_max_observations: int = 2
    near_duplicate_distance_world: float = 4.5
    low_texture_patch_radius: int = 6
    low_texture_var_threshold: float = 18.0


def _read_bgr_image(path: Path) -> np.ndarray:
    buf = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f'无法解码底图文件: {path}')
    return img


def _write_png_image(path: Path, img: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode('.png', img)
    if not ok:
        raise RuntimeError(f'PNG 编码失败: {path}')
    encoded.tofile(str(path))


def _short_node_label(node_id: str) -> str:
    """提取节点唯一短标识（取最后一个冒号后前 4 位，无冒号则取前 4 位）。"""
    tail = str(node_id).rsplit(':', 1)[-1]
    return tail[:4] if tail else str(node_id)[:4]


def load_region_manifest_and_image(
    maps_root: Path,
    region_id: str,
) -> Tuple[CoordinateTransform, np.ndarray, Dict[str, Any]]:
    """加载区域底图与 _manifest.json，并通过统一 RegionRegistry.from_region_manifest 构造精确 CoordinateTransform。"""
    reg_dir = Path(maps_root) / str(region_id)
    manifest_path = reg_dir / '_manifest.json'
    if not manifest_path.is_file():
        raise FileNotFoundError(f'区域 {region_id!r} 缺少 _manifest.json: {reg_dir}')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if not isinstance(manifest, dict):
        raise ValueError(f'区域 {region_id!r} 清单格式无效: {manifest_path}')
    img_path = reg_dir / str(manifest.get('file') or '_map-frame.png')
    if not img_path.is_file():
        raise FileNotFoundError(f'区域 {region_id!r} 缺少底图文件: {img_path}')
    img_bgr = _read_bgr_image(img_path)
    reg = RegionRegistry.from_region_manifest(manifest_path, region_id=region_id)
    return reg.transform, img_bgr, manifest


def load_nodes_from_db_or_json(
    db_path: Optional[Path] = None,
    json_path: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """优先从 SQLite nav.db 读取资源点，不可用时回退至 learned_world.json。"""
    if db_path is not None and Path(db_path).is_file():
        conn = sqlite3.connect(f'file:{Path(db_path).resolve()}?mode=ro', uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                'SELECT node_id, material_type, region_id, x, y, expected_yield, status, confidence, metadata_json '
                'FROM resource_nodes ORDER BY region_id, node_id'
            ).fetchall()
        finally:
            conn.close()
        out: List[Dict[str, Any]] = []
        for r in rows:
            meta: Dict[str, Any] = {}
            try:
                meta = json.loads(r['metadata_json'] or '{}')
            except Exception:
                meta = {}
            out.append(
                {
                    'node_id': str(r['node_id']),
                    'material_type': str(r['material_type']),
                    'region_id': str(r['region_id']),
                    'x': float(r['x']),
                    'y': float(r['y']),
                    'est_qty': int(r['expected_yield'] or 1),
                    'status': str(r['status'] or 'AVAILABLE'),
                    'confidence': float(r['confidence'] or 0.0),
                    'observations': int(meta.get('observations', 1) or 1),
                    'source': str(meta.get('source', 'db')),
                }
            )
        return out, f'sqlite:{db_path}'

    if json_path is not None and Path(json_path).is_file():
        raw = json.loads(Path(json_path).read_text(encoding='utf-8'))
        items = raw.get('resources', []) if isinstance(raw, dict) else []
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            out.append(
                {
                    'node_id': str(item['node_id']),
                    'material_type': str(item.get('material_type', 'starlight_pursuit')),
                    'region_id': str(item['region_id']),
                    'x': float(item['x']),
                    'y': float(item['y']),
                    'est_qty': int(item.get('est_qty', 1)),
                    'status': str(item.get('status', 'AVAILABLE')),
                    'confidence': float(item.get('confidence', 0.85)),
                    'observations': int(item.get('observations', 1)),
                    'source': str(item.get('source', 'learned_json')),
                }
            )
        return out, f'json:{json_path}'

    raise FileNotFoundError(f'既未找到有效数据库 ({db_path}) 也未找到 JSON 回退文件 ({json_path})')


def _extract_road_points_from_terrain_dict(data: Dict[str, Any]) -> List[Tuple[float, float]]:
    """从 TerrainMap.to_dict() 或紧凑 road_cells JSON 中提取全部 ROAD 栅格中心的世界坐标。"""
    pts: List[Tuple[float, float]] = []
    # 兼容直接传入 road_cells: [[x, y], ...]
    raw_road = data.get('road_cells')
    if isinstance(raw_road, list):
        for item in raw_road:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                pts.append((float(item[0]), float(item[1])))
        if pts:
            return pts

    # 兼容 TerrainMap.to_dict() 标准结构（terrain_grid + region.bounds）与旧结构（grid + bounds）
    grid = data.get('terrain_grid')
    if grid is None:
        grid = data.get('grid')
    region_obj = data.get('region')
    bounds = (
        region_obj.get('bounds')
        if isinstance(region_obj, dict) and isinstance(region_obj.get('bounds'), dict)
        else None
    )
    if bounds is None:
        bounds = data.get('bounds') if isinstance(data.get('bounds'), dict) else {}
    cell_size = float(data.get('cell_size_world', 10.0))
    min_x = float(bounds.get('min_x', 0.0))
    min_y = float(bounds.get('min_y', 0.0))
    road_val = int(TerrainType.ROAD)  # 0 (FLAT_GRASS == 1)
    if isinstance(grid, list):
        for r_idx, row in enumerate(grid):
            if not isinstance(row, list):
                continue
            for c_idx, val in enumerate(row):
                is_road = (
                    (isinstance(val, (int, np.integer)) and not isinstance(val, bool) and int(val) == road_val)
                    or (isinstance(val, str) and val.strip().upper() == 'ROAD')
                )
                if is_road:
                    wx = min_x + (c_idx + 0.5) * cell_size
                    wy = min_y + (r_idx + 0.5) * cell_size
                    pts.append((wx, wy))
    return pts


def load_road_cells_for_region(
    region_id: str,
    terrain_dir: Optional[Path] = None,
    learned_json: Optional[Path] = None,
) -> List[Tuple[float, float]]:
    """加载指定区域的 ROAD 通行走廊世界坐标点集（无对应地形 JSON 时返回空列表）。"""
    if terrain_dir is not None and Path(terrain_dir).is_dir():
        for cand in (
            Path(terrain_dir) / f'{region_id}.json',
            Path(terrain_dir) / f'terrain_{region_id}.json',
        ):
            if cand.is_file():
                try:
                    data = json.loads(cand.read_text(encoding='utf-8'))
                    if isinstance(data, dict):
                        return _extract_road_points_from_terrain_dict(data)
                except Exception:
                    pass
    if learned_json is not None and Path(learned_json).is_file():
        try:
            raw = json.loads(Path(learned_json).read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                rt = raw.get('region_terrains')
                if isinstance(rt, dict) and isinstance(rt.get(region_id), dict):
                    return _extract_road_points_from_terrain_dict(rt[region_id])
                rrc = raw.get('region_road_cells')
                if isinstance(rrc, dict) and isinstance(rrc.get(region_id), list):
                    return _extract_road_points_from_terrain_dict({'road_cells': rrc[region_id]})
        except Exception:
            pass
    return []


def audit_region_nodes(
    region_id: str,
    nodes: Sequence[Dict[str, Any]],
    transform: CoordinateTransform,
    base_bgr: np.ndarray,
    road_points: Sequence[Tuple[float, float]] = (),
    config: Optional[AuditConfig] = None,
) -> Dict[str, Any]:
    """对单区域全部节点执行坐标投影与四类异常规则体检。"""
    cfg = config or AuditConfig()
    h, w = base_bgr.shape[:2]
    gray = cv2.cvtColor(base_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)

    margin_x = w * float(cfg.border_margin_ratio)
    margin_y = h * float(cfg.border_margin_ratio)

    road_arr = np.asarray(road_points, dtype=np.float64) if road_points else np.empty((0, 2), dtype=np.float64)
    has_road_grid = road_arr.shape[0] > 0
    isolation_basis = 'road_cells' if has_road_grid else 'node_cluster_fallback'

    # 预先计算全部节点世界坐标数组，用于 O(N^2) 邻近度与重复检测
    coords_arr = np.array([[float(n['x']), float(n['y'])] for n in nodes], dtype=np.float64) if nodes else np.empty((0, 2), dtype=np.float64)

    audited_items: List[Dict[str, Any]] = []
    counts = {
        'total_nodes': len(nodes),
        'out_of_bounds': 0,
        'isolated_from_road': 0,
        'near_duplicate': 0,
        'low_texture_surface': 0,
        'flagged_any': 0,
        'prune_candidates': 0,
    }
    near_dup_pairs: List[Tuple[str, str, float]] = []

    for idx, node in enumerate(nodes):
        wx, wy = float(node['x']), float(node['y'])
        px, py = transform.world_to_pixel(WorldCoord(region_id=region_id, x=wx, y=wy))
        obs = int(node.get('observations', 1))
        conf = float(node.get('confidence', 0.0))

        flags: List[str] = []

        # 1. out_of_bounds（越界或落入底图边缘 2% 边框内）
        is_oob = bool(px < margin_x or px >= (w - margin_x) or py < margin_y or py >= (h - margin_y))
        if is_oob:
            flags.append('out_of_bounds')
            counts['out_of_bounds'] += 1

        # 2. isolated_from_road（距离最近 ROAD 栅格或同区邻点超阈值且观测 <= 2）
        nearest_ref_dist: Optional[float] = None
        if has_road_grid:
            dists = np.hypot(road_arr[:, 0] - wx, road_arr[:, 1] - wy)
            nearest_ref_dist = float(np.min(dists))
        elif len(nodes) > 1:
            dists = np.hypot(coords_arr[:, 0] - wx, coords_arr[:, 1] - wy)
            dists[idx] = float('inf')
            nearest_ref_dist = float(np.min(dists))

        if (
            nearest_ref_dist is not None
            and nearest_ref_dist > float(cfg.isolated_distance_world)
            and obs <= int(cfg.isolated_max_observations)
        ):
            flags.append('isolated_from_road')
            counts['isolated_from_road'] += 1

        # 3. near_duplicate（同区域内存在距离 < 4.5 的其他节点）
        nearest_node_dist: Optional[float] = None
        nearest_node_id: Optional[str] = None
        if len(nodes) > 1:
            ndists = np.hypot(coords_arr[:, 0] - wx, coords_arr[:, 1] - wy)
            ndists[idx] = float('inf')
            min_j = int(np.argmin(ndists))
            nearest_node_dist = float(ndists[min_j])
            nearest_node_id = str(nodes[min_j]['node_id'])
            if nearest_node_dist < float(cfg.near_duplicate_distance_world):
                flags.append('near_duplicate')
                counts['near_duplicate'] += 1
                if idx < min_j:
                    near_dup_pairs.append((str(node['node_id']), nearest_node_id, round(nearest_node_dist, 3)))

        # 4. low_texture_surface（在图像内时检测邻域灰度局部方差）
        local_var: Optional[float] = None
        ix, iy = int(round(px)), int(round(py))
        if 0 <= ix < w and 0 <= iy < h:
            r = int(cfg.low_texture_patch_radius)
            x0, x1 = max(0, ix - r), min(w, ix + r + 1)
            y0, y1 = max(0, iy - r), min(h, iy + r + 1)
            patch = gray[y0:y1, x0:x1]
            if patch.size > 0:
                local_var = float(np.var(patch))
                if local_var < float(cfg.low_texture_var_threshold):
                    flags.append('low_texture_surface')
                    counts['low_texture_surface'] += 1

        is_prune_candidate = bool('out_of_bounds' in flags or 'isolated_from_road' in flags)
        if flags:
            counts['flagged_any'] += 1
        if is_prune_candidate:
            counts['prune_candidates'] += 1

        audited_items.append(
            {
                'node_id': str(node['node_id']),
                'short_id': _short_node_label(str(node['node_id'])),
                'material_type': str(node.get('material_type', 'starlight_pursuit')),
                'x': round(wx, 3),
                'y': round(wy, 3),
                'px': round(px, 2),
                'py': round(py, 2),
                'observations': obs,
                'confidence': round(conf, 4),
                'nearest_ref_dist': round(nearest_ref_dist, 3) if nearest_ref_dist is not None else None,
                'nearest_node_dist': round(nearest_node_dist, 3) if nearest_node_dist is not None else None,
                'local_texture_var': round(local_var, 2) if local_var is not None else None,
                'flags': flags,
                'prune_candidate': is_prune_candidate,
            }
        )

    return {
        'region_id': region_id,
        'image_size': [w, h],
        'road_cells_count': len(road_points),
        'isolation_basis': isolation_basis,
        'summary': counts,
        'near_duplicate_pairs': [
            {'node_a': a, 'node_b': b, 'distance': d} for a, b, d in near_dup_pairs
        ],
        'nodes': audited_items,
    }


def render_region_overlay(
    base_bgr: np.ndarray,
    transform: CoordinateTransform,
    region_audit: Dict[str, Any],
    road_points: Sequence[Tuple[float, float]] = (),
) -> np.ndarray:
    """在底图原图上叠加半透明 ROAD 走廊与分级着色的资源节点、短 ID 及图例。"""
    canvas = base_bgr.copy()
    h, w = canvas.shape[:2]
    region_id = str(region_audit['region_id'])

    # 1. 半透明青色绘制 ROAD 走廊栅格
    if road_points:
        overlay = canvas.copy()
        for rx, ry in road_points:
            px, py = transform.world_to_pixel(WorldCoord(region_id=region_id, x=float(rx), y=float(ry)))
            ix, iy = int(round(px)), int(round(py))
            if 0 <= ix < w and 0 <= iy < h:
                cv2.rectangle(overlay, (ix - 4, iy - 4), (ix + 4, iy + 4), (245, 225, 60), -1)
        cv2.addWeighted(overlay, 0.38, canvas, 0.62, 0.0, canvas)

    # 2. 绘制 2% 边缘安全边界虚线框
    mx = max(1, int(round(w * 0.02)))
    my = max(1, int(round(h * 0.02)))
    cv2.rectangle(canvas, (mx, my), (w - mx - 1, h - my - 1), (180, 180, 180), 1)

    # 3. 按观测/置信度/异常状态绘制节点与短 ID
    radius = max(4, min(8, int(round(min(w, h) / 170.0))))
    for item in region_audit['nodes']:
        px, py = float(item['px']), float(item['py'])
        flags = item['flags']
        obs = int(item['observations'])
        conf = float(item['confidence'])
        label = str(item['short_id'])

        draw_x = max(radius + 2, min(w - radius - 2, int(round(px))))
        draw_y = max(radius + 2, min(h - radius - 2, int(round(py))))

        if flags:
            color = (35, 35, 245)  # 红色：异常/离群/重复/低纹理
            cv2.circle(canvas, (draw_x, draw_y), radius + 3, color, 2, cv2.LINE_AA)
            cv2.circle(canvas, (draw_x, draw_y), radius, color, -1, cv2.LINE_AA)
        elif obs >= 2 and conf >= 0.88:
            color = (60, 225, 80)  # 绿色：高置信多次观测
            cv2.circle(canvas, (draw_x, draw_y), radius, color, -1, cv2.LINE_AA)
            cv2.circle(canvas, (draw_x, draw_y), radius + 1, (20, 70, 20), 1, cv2.LINE_AA)
        else:
            color = (40, 225, 245)  # 黄色：单次/低观测
            cv2.circle(canvas, (draw_x, draw_y), radius, color, -1, cv2.LINE_AA)
            cv2.circle(canvas, (draw_x, draw_y), radius + 1, (30, 60, 80), 1, cv2.LINE_AA)

        tx = min(w - 42, draw_x + radius + 3)
        ty = max(14, draw_y + 4)
        cv2.putText(canvas, label, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (10, 10, 10), 2, cv2.LINE_AA)
        cv2.putText(canvas, label, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (245, 245, 245), 1, cv2.LINE_AA)

    # 4. 顶部信息栏
    s = region_audit['summary']
    bar_h = 34
    bar = canvas[:bar_h, :].copy()
    bar[:] = (22, 26, 34)
    cv2.addWeighted(bar, 0.78, canvas[:bar_h, :], 0.22, 0.0, canvas[:bar_h, :])
    header = (
        f'{region_id} | total={s["total_nodes"]} | oob={s["out_of_bounds"]} '
        f'| iso={s["isolated_from_road"]} | dup={s["near_duplicate"]} '
        f'| lowtex={s["low_texture_surface"]} | [G:obs>=2 Y:obs=1 R:flag]'
    )
    cv2.putText(canvas, header, (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (240, 244, 248), 1, cv2.LINE_AA)
    return canvas


def build_overview_grid(
    overlays: Sequence[Tuple[str, np.ndarray]],
    tile_size: int = 512,
    cols: int = 3,
) -> np.ndarray:
    """将多区域叠图拼合为总览网格图（如 2x3 overview_6regions.png）。"""
    if not overlays:
        return np.zeros((tile_size, tile_size, 3), dtype=np.uint8)
    n = len(overlays)
    c = max(1, min(int(cols), n))
    r = int(math.ceil(n / float(c)))
    grid = np.full((r * tile_size, c * tile_size, 3), 18, dtype=np.uint8)

    for idx, (_rid, img) in enumerate(overlays):
        row_i = idx // c
        col_i = idx % c
        h, w = img.shape[:2]
        scale = min(tile_size / float(w), tile_size / float(h))
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
        y0 = row_i * tile_size + (tile_size - nh) // 2
        x0 = col_i * tile_size + (tile_size - nw) // 2
        grid[y0 : y0 + nh, x0 : x0 + nw] = resized
        cv2.rectangle(
            grid,
            (col_i * tile_size, row_i * tile_size),
            ((col_i + 1) * tile_size - 1, (row_i + 1) * tile_size - 1),
            (60, 68, 82),
            1,
        )
    return grid


def apply_safe_prune(
    db_path: Path,
    audit_report: Dict[str, Any],
    out_dir: Path,
    export_json_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """显式 --apply-prune 安全清洗：先原子备份 SQLite，再移除命中的越界/孤立假点并同步 JSON。"""
    db_file = Path(db_path)
    if not db_file.is_file():
        raise FileNotFoundError(f'无法执行清洗，数据库不存在: {db_file}')

    ts_tag = datetime.now().strftime('%Y%m%d_%H%M%S')
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    backup_path = out_dir / f'nav.db.bak.{ts_tag}'

    # 使用 SQLite 原生 online backup API 保证 WAL 模式一致性备份
    src_conn = sqlite3.connect(str(db_file))
    dst_conn = sqlite3.connect(str(backup_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    prune_ids: List[str] = []
    for reg_data in audit_report.get('regions', {}).values():
        for n in reg_data.get('nodes', []):
            if n.get('prune_candidate'):
                prune_ids.append(str(n['node_id']))

    removed_count = 0
    conn = sqlite3.connect(str(db_file))
    try:
        with conn:
            for nid in prune_ids:
                cur = conn.execute('DELETE FROM resource_nodes WHERE node_id = ?', (nid,))
                removed_count += int(cur.rowcount or 0)
        remaining_rows = conn.execute(
            'SELECT node_id, material_type, region_id, x, y, expected_yield, confidence, metadata_json '
            'FROM resource_nodes ORDER BY region_id, node_id'
        ).fetchall()
    finally:
        conn.close()

    exported_json: Optional[str] = None
    if export_json_path is not None:
        exp_path = Path(export_json_path)
        existing_meta: Dict[str, Any] = {}
        if exp_path.is_file():
            try:
                existing_meta = json.loads(exp_path.read_text(encoding='utf-8'))
            except Exception:
                existing_meta = {}
        resources_out: List[Dict[str, Any]] = []
        for row in remaining_rows:
            meta = {}
            try:
                meta = json.loads(row[7] or '{}')
            except Exception:
                meta = {}
            resources_out.append(
                {
                    'node_id': str(row[0]),
                    'material_type': str(row[1]),
                    'region_id': str(row[2]),
                    'x': round(float(row[3]), 3),
                    'y': round(float(row[4]), 3),
                    'est_qty': int(row[5] or 1),
                    'confidence': round(float(row[6] or 0.0), 4),
                    'source': str(meta.get('source', 'video_open_world')),
                    'observations': int(meta.get('observations', 1) or 1),
                }
            )
        payload: Dict[str, Any] = {
            'schema_version': existing_meta.get('schema_version', 'learned_world_v1'),
            'region_id': existing_meta.get('region_id', ''),
            'video_sources': existing_meta.get('video_sources', []),
            'learned_road_cells': existing_meta.get('learned_road_cells', 0),
            'resources': resources_out,
        }
        if 'regions_detected' in existing_meta:
            payload['regions_detected'] = existing_meta['regions_detected']
        if 'region_terrains' in existing_meta:
            payload['region_terrains'] = existing_meta['region_terrains']
        if 'region_road_cells' in existing_meta:
            payload['region_road_cells'] = existing_meta['region_road_cells']
        exp_path.parent.mkdir(parents=True, exist_ok=True)
        exp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        exported_json = str(exp_path)

    return {
        'applied': True,
        'backup_path': str(backup_path),
        'removed_count': removed_count,
        'removed_node_ids': prune_ids,
        'remaining_count': len(remaining_rows),
        'exported_json': exported_json,
    }


def run_world_audit(
    *,
    db_path: Optional[Path] = Path('data/nav.db'),
    json_path: Optional[Path] = Path('data/learned_world.json'),
    maps_root: Path = Path('maps'),
    terrain_dir: Optional[Path] = None,
    out_dir: Path = Path('cache/map_audit'),
    apply_prune: bool = False,
    export_json_path: Optional[Path] = None,
    config: Optional[AuditConfig] = None,
) -> Dict[str, Any]:
    """执行全区域点位叠图渲染与异常审计，返回完整报告字典。"""
    cfg = config or AuditConfig()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    all_nodes, data_source = load_nodes_from_db_or_json(db_path=db_path, json_path=json_path)
    by_region: Dict[str, List[Dict[str, Any]]] = {}
    for n in all_nodes:
        by_region.setdefault(str(n['region_id']), []).append(n)

    region_reports: Dict[str, Any] = {}
    overlays_for_grid: List[Tuple[str, np.ndarray]] = []
    exported_files: List[str] = []
    totals = {
        'total_nodes': 0,
        'out_of_bounds': 0,
        'isolated_from_road': 0,
        'near_duplicate': 0,
        'low_texture_surface': 0,
        'flagged_any': 0,
        'prune_candidates': 0,
    }

    for region_id in sorted(by_region.keys()):
        nodes = by_region[region_id]
        try:
            transform, base_bgr, _manifest = load_region_manifest_and_image(maps_root, region_id)
        except FileNotFoundError as exc:
            region_reports[region_id] = {'region_id': region_id, 'error': str(exc), 'summary': {'total_nodes': len(nodes)}}
            continue

        road_pts = load_road_cells_for_region(region_id, terrain_dir=terrain_dir, learned_json=json_path)
        reg_audit = audit_region_nodes(
            region_id=region_id,
            nodes=nodes,
            transform=transform,
            base_bgr=base_bgr,
            road_points=road_pts,
            config=cfg,
        )
        overlay_img = render_region_overlay(base_bgr, transform, reg_audit, road_points=road_pts)
        overlay_path = out_dir / f'{region_id}_overlay.png'
        _write_png_image(overlay_path, overlay_img)
        reg_audit['overlay_path'] = str(overlay_path.resolve())
        exported_files.append(str(overlay_path.resolve()))
        overlays_for_grid.append((region_id, overlay_img))
        region_reports[region_id] = reg_audit

        for k in totals:
            totals[k] += int(reg_audit['summary'][k])

    overview_path = out_dir / 'overview_6regions.png'
    if overlays_for_grid:
        overview_img = build_overview_grid(overlays_for_grid, tile_size=512, cols=3)
        _write_png_image(overview_path, overview_img)
        exported_files.append(str(overview_path.resolve()))

    report: Dict[str, Any] = {
        'schema_version': 'world_audit_v1',
        'generated_at': datetime.now().isoformat(timespec='seconds'),
        'data_source': data_source,
        'mode': 'apply_prune' if apply_prune else 'prune_dry_run',
        'config': {
            'border_margin_ratio': cfg.border_margin_ratio,
            'isolated_distance_world': cfg.isolated_distance_world,
            'isolated_max_observations': cfg.isolated_max_observations,
            'near_duplicate_distance_world': cfg.near_duplicate_distance_world,
            'low_texture_var_threshold': cfg.low_texture_var_threshold,
        },
        'totals': totals,
        'overview_path': str(overview_path.resolve()) if overlays_for_grid else None,
        'exported_files': exported_files,
        'regions': region_reports,
        'prune_result': {
            'applied': False,
            'would_remove_count': totals['prune_candidates'],
            'backup_path': None,
        },
    }

    if apply_prune:
        if db_path is None:
            raise ValueError('--apply-prune 需要有效的 --db 路径')
        report['prune_result'] = apply_safe_prune(
            db_path=Path(db_path),
            audit_report=report,
            out_dir=out_dir,
            export_json_path=export_json_path or json_path,
        )

    report_path = out_dir / 'audit_report.json'
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    report['audit_report_path'] = str(report_path.resolve())
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='学习点位叠图可视化、四类异常审计与带自动备份的安全清洗工具'
    )
    parser.add_argument('--db', type=str, default='data/nav.db', help='SQLite 数据库路径（默认 data/nav.db）')
    parser.add_argument('--json', type=str, default='data/learned_world.json', help='JSON 回退/同步导出路径')
    parser.add_argument('--maps-root', type=str, default='maps', help='区域底图根目录（默认 maps）')
    parser.add_argument('--terrain-dir', type=str, default='', help='可选：区域地形 JSON 目录（含 ROAD 栅格）')
    parser.add_argument('--out-dir', type=str, default='cache/map_audit', help='叠图与审计报告输出目录')
    parser.add_argument('--prune-dry-run', action='store_true', default=True, help='只读审计模式（默认，不写库）')
    parser.add_argument('--apply-prune', action='store_true', default=False, help='显式执行备份后清洗假点')
    parser.add_argument('--isolated-dist', type=float, default=25.0, help='孤立点距离阈值（世界单位）')
    parser.add_argument('--dup-dist', type=float, default=4.5, help='疑似重复点距离阈值（世界单位）')
    parser.add_argument('--texture-var', type=float, default=18.0, help='低纹理区灰度方差阈值')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    cfg = AuditConfig(
        isolated_distance_world=float(args.isolated_dist),
        near_duplicate_distance_world=float(args.dup_dist),
        low_texture_var_threshold=float(args.texture_var),
    )
    report = run_world_audit(
        db_path=Path(args.db) if args.db else None,
        json_path=Path(args.json) if args.json else None,
        maps_root=Path(args.maps_root),
        terrain_dir=Path(args.terrain_dir) if args.terrain_dir else None,
        out_dir=Path(args.out_dir),
        apply_prune=bool(args.apply_prune),
        config=cfg,
    )
    compact = {
        'schema_version': report['schema_version'],
        'mode': report['mode'],
        'data_source': report['data_source'],
        'totals': report['totals'],
        'prune_result': report['prune_result'],
        'overview_path': report['overview_path'],
        'audit_report_path': report['audit_report_path'],
        'regions_summary': {
            rid: r.get('summary', {}) for rid, r in report['regions'].items()
        },
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
