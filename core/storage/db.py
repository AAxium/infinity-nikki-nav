"""SQLite WAL 持久化引擎（零 OK-script 依赖，支持线程安全事务与跨进程重启恢复）。

核心表：
  - schema_meta       : 数据库 Schema 版本元数据
  - resource_nodes    : 动态资源点（类型、区域、坐标、预期数量、状态/冷却、置信度）
  - collection_logs   : 采集执行流水日志
  - obstacle_hotspots : 运行时动态障碍热区持久化
  - replan_events     : 动态重规划事件日志
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

from core.contracts import WorldCoord
from core.mapping.terrain import DynamicObstacle

SCHEMA_VERSION: int = 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_nodes (
    node_id TEXT PRIMARY KEY,
    material_type TEXT NOT NULL,
    region_id TEXT NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    z REAL NOT NULL DEFAULT 0.0,
    expected_yield INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'AVAILABLE',
    confidence REAL NOT NULL DEFAULT 1.0,
    respawn_seconds REAL NOT NULL DEFAULT 86400.0,
    last_collected_at REAL,
    next_available_at REAL,
    updated_at REAL NOT NULL DEFAULT 0.0,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_resource_nodes_material
    ON resource_nodes (material_type);
CREATE INDEX IF NOT EXISTS idx_resource_nodes_region
    ON resource_nodes (region_id);
CREATE INDEX IF NOT EXISTS idx_resource_nodes_status
    ON resource_nodes (status);
CREATE INDEX IF NOT EXISTS idx_resource_nodes_reg_mat_xy
    ON resource_nodes (region_id, material_type, x, y);
CREATE INDEX IF NOT EXISTS idx_resource_nodes_cooldown
    ON resource_nodes (status, next_available_at)
    WHERE status IN ('COLLECTED_COOLDOWN', 'UNAVAILABLE') AND next_available_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS collection_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT NOT NULL,
    material_type TEXT NOT NULL,
    actual_yield INTEGER NOT NULL DEFAULT 0,
    success INTEGER NOT NULL DEFAULT 1,
    timestamp REAL NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_collection_logs_node
    ON collection_logs (node_id);

CREATE TABLE IF NOT EXISTS obstacle_hotspots (
    obstacle_id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    radius_world REAL NOT NULL,
    penalty_cost REAL NOT NULL DEFAULT 5.0,
    is_hard_block INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0.0,
    expires_at REAL
);

CREATE INDEX IF NOT EXISTS idx_obstacle_hotspots_region
    ON obstacle_hotspots (region_id);

CREATE TABLE IF NOT EXISTS replan_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    region_id TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    old_target_id TEXT,
    new_target_id TEXT,
    timestamp REAL NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_replan_events_region
    ON replan_events (region_id);
"""


class NavDatabase:
    """独立导航与资源数据库（SQLite WAL 模式，线程安全）。"""

    def __init__(
        self,
        db_path: str | Path = 'data/nav.db',
        timeout_s: float = 10.0,
    ) -> None:
        self._db_path_str: str = str(db_path)
        self._timeout_s: float = max(0.0, float(timeout_s))
        self._is_memory: bool = self._db_path_str == ':memory:'
        if not self._is_memory:
            Path(self._db_path_str).parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = sqlite3.connect(
            self._db_path_str,
            timeout=self._timeout_s,
            check_same_thread=False,
            isolation_level=None,  # 显式事务控制
        )
        self._conn.row_factory = sqlite3.Row
        try:
            self._journal_mode: str = self._configure_connection()
            self._init_schema()
        except Exception:
            self.close()
            raise

    def _configure_connection(self) -> str:
        conn = self._require_conn()
        mode_row = conn.execute('PRAGMA journal_mode=WAL;').fetchone()
        conn.execute('PRAGMA synchronous=NORMAL;')
        conn.execute('PRAGMA foreign_keys=ON;')
        busy_timeout_ms = max(0, int(round(self._timeout_s * 1000.0)))
        conn.execute(f'PRAGMA busy_timeout={busy_timeout_ms};')
        return str(mode_row[0]).lower() if mode_row is not None else 'unknown'

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._require_conn()
            conn.executescript(_SCHEMA_SQL)
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError('NavDatabase 连接已关闭')
        return self._conn

    @property
    def db_path(self) -> str:
        return self._db_path_str

    @property
    def journal_mode(self) -> str:
        return self._journal_mode

    @property
    def schema_version(self) -> int:
        with self._lock:
            row = self._require_conn().execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            return int(row['value']) if row is not None else 0

    def __enter__(self) -> 'NavDatabase':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """线程安全原子事务上下文（支持嵌套复用）。"""
        with self._lock:
            conn = self._require_conn()
            in_tx = conn.in_transaction
            if not in_tx:
                conn.execute('BEGIN IMMEDIATE')
            try:
                yield conn
                if not in_tx:
                    conn.execute('COMMIT')
            except Exception:
                if not in_tx and conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise

    # ---------------- resource_nodes ----------------

    def upsert_resource_node(self, row: Dict[str, Any]) -> None:
        self.upsert_resource_nodes([row])

    def upsert_resource_nodes(self, rows: Iterable[Dict[str, Any]]) -> int:
        sql = """
        INSERT INTO resource_nodes (
            node_id, material_type, region_id, x, y, z,
            expected_yield, status, confidence, respawn_seconds,
            last_collected_at, next_available_at, updated_at, metadata_json
        ) VALUES (
            :node_id, :material_type, :region_id, :x, :y, :z,
            :expected_yield, :status, :confidence, :respawn_seconds,
            :last_collected_at, :next_available_at, :updated_at, :metadata_json
        )
        ON CONFLICT(node_id) DO UPDATE SET
            material_type = excluded.material_type,
            region_id = excluded.region_id,
            x = excluded.x,
            y = excluded.y,
            z = excluded.z,
            expected_yield = excluded.expected_yield,
            status = excluded.status,
            confidence = excluded.confidence,
            respawn_seconds = excluded.respawn_seconds,
            last_collected_at = excluded.last_collected_at,
            next_available_at = excluded.next_available_at,
            updated_at = excluded.updated_at,
            metadata_json = excluded.metadata_json
        """
        payload = [self._normalize_resource_row(r) for r in rows]
        if not payload:
            return 0
        with self.transaction() as conn:
            conn.executemany(sql, payload)
        return len(payload)

    @staticmethod
    def _normalize_resource_row(row: Dict[str, Any]) -> Dict[str, Any]:
        meta = row.get('metadata_json')
        if meta is None:
            meta = json.dumps(row.get('metadata') or {}, ensure_ascii=False)
        elif not isinstance(meta, str):
            meta = json.dumps(meta, ensure_ascii=False)
        return {
            'node_id': str(row['node_id']),
            'material_type': str(row['material_type']),
            'region_id': str(row['region_id']),
            'x': float(row['x']),
            'y': float(row['y']),
            'z': float(row.get('z', 0.0)),
            'expected_yield': int(row.get('expected_yield', 1)),
            'status': str(row.get('status', 'AVAILABLE')).upper(),
            'confidence': float(row.get('confidence', 1.0)),
            'respawn_seconds': float(row.get('respawn_seconds', 86400.0)),
            'last_collected_at': (
                float(row['last_collected_at'])
                if row.get('last_collected_at') is not None else None
            ),
            'next_available_at': (
                float(row['next_available_at'])
                if row.get('next_available_at') is not None else None
            ),
            'updated_at': float(row.get('updated_at', time.time())),
            'metadata_json': meta,
        }

    def get_resource_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._require_conn().execute(
                'SELECT * FROM resource_nodes WHERE node_id = ?',
                (str(node_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def delete_resource_node(self, node_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                'DELETE FROM resource_nodes WHERE node_id = ?',
                (str(node_id),),
            )
            return cur.rowcount > 0

    def query_resource_nodes(
        self,
        material_types: Optional[Sequence[str]] = None,
        region_id: Optional[str] = None,
        statuses: Optional[Sequence[str]] = None,
        min_confidence: float = 0.0,
        min_x: Optional[float] = None,
        max_x: Optional[float] = None,
        min_y: Optional[float] = None,
        max_y: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = ['confidence >= ?']
        params: List[Any] = [float(min_confidence)]

        if region_id is not None:
            clauses.append('region_id = ?')
            params.append(str(region_id))
        if material_types is not None:
            mats = [str(m) for m in material_types]
            if not mats:
                return []
            placeholders = ','.join('?' for _ in mats)
            clauses.append(f'material_type IN ({placeholders})')
            params.extend(mats)
        if statuses is not None:
            st_list = [str(s).upper() for s in statuses]
            if not st_list:
                return []
            placeholders = ','.join('?' for _ in st_list)
            clauses.append(f'status IN ({placeholders})')
            params.extend(st_list)
        if min_x is not None:
            clauses.append('x >= ?')
            params.append(float(min_x))
        if max_x is not None:
            clauses.append('x <= ?')
            params.append(float(max_x))
        if min_y is not None:
            clauses.append('y >= ?')
            params.append(float(min_y))
        if max_y is not None:
            clauses.append('y <= ?')
            params.append(float(max_y))

        sql = f"SELECT * FROM resource_nodes WHERE {' AND '.join(clauses)} ORDER BY node_id ASC"
        with self._lock:
            rows = self._require_conn().execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def refresh_expired_cooldowns(self, now_ts: float) -> int:
        """将已过刷新冷却期的 COLLECTED_COOLDOWN / UNAVAILABLE 点位自动恢复为 AVAILABLE。"""
        ts = float(now_ts)
        with self._lock:
            conn = self._require_conn()
            has_expired = conn.execute(
                """
                SELECT 1
                FROM resource_nodes
                WHERE status IN ('COLLECTED_COOLDOWN', 'UNAVAILABLE')
                  AND next_available_at IS NOT NULL
                  AND next_available_at <= ?
                LIMIT 1
                """,
                (ts,),
            ).fetchone()
            if has_expired is None:
                return 0
            sql = """
            UPDATE resource_nodes
            SET status = 'AVAILABLE',
                next_available_at = NULL,
                updated_at = ?
            WHERE status IN ('COLLECTED_COOLDOWN', 'UNAVAILABLE')
              AND next_available_at IS NOT NULL
              AND next_available_at <= ?
            """
            with self.transaction() as tx_conn:
                cur = tx_conn.execute(sql, (ts, ts))
                return int(cur.rowcount)

    # ---------------- collection_logs ----------------

    def add_collection_log(
        self,
        node_id: str,
        material_type: str,
        actual_yield: int,
        success: bool,
        timestamp: Optional[float] = None,
        notes: str = '',
    ) -> int:
        ts = float(time.time() if timestamp is None else timestamp)
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO collection_logs (
                    node_id, material_type, actual_yield, success, timestamp, notes
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(node_id), str(material_type), int(actual_yield), 1 if success else 0, ts, str(notes)),
            )
            return int(cur.lastrowid)

    def list_collection_logs(
        self,
        node_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            if node_id is not None:
                rows = self._require_conn().execute(
                    'SELECT * FROM collection_logs WHERE node_id = ? ORDER BY log_id DESC LIMIT ?',
                    (str(node_id), int(limit)),
                ).fetchall()
            else:
                rows = self._require_conn().execute(
                    'SELECT * FROM collection_logs ORDER BY log_id DESC LIMIT ?',
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    # ---------------- obstacle_hotspots ----------------

    def upsert_obstacle_hotspot(self, obstacle: DynamicObstacle) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO obstacle_hotspots (
                    obstacle_id, region_id, x, y, radius_world,
                    penalty_cost, is_hard_block, reason, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(obstacle_id) DO UPDATE SET
                    region_id = excluded.region_id,
                    x = excluded.x,
                    y = excluded.y,
                    radius_world = excluded.radius_world,
                    penalty_cost = excluded.penalty_cost,
                    is_hard_block = excluded.is_hard_block,
                    reason = excluded.reason,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    obstacle.obstacle_id,
                    obstacle.region_id,
                    float(obstacle.center.x),
                    float(obstacle.center.y),
                    float(obstacle.radius_world),
                    float(obstacle.penalty_cost),
                    1 if obstacle.is_hard_block else 0,
                    obstacle.reason,
                    float(obstacle.created_at),
                    float(obstacle.expires_at) if obstacle.expires_at is not None else None,
                ),
            )

    def delete_obstacle_hotspot(self, obstacle_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                'DELETE FROM obstacle_hotspots WHERE obstacle_id = ?',
                (str(obstacle_id),),
            )
            return cur.rowcount > 0

    def prune_expired_obstacles(self, now_ts: float) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                'DELETE FROM obstacle_hotspots WHERE expires_at IS NOT NULL AND expires_at <= ?',
                (float(now_ts),),
            )
            return int(cur.rowcount)

    def list_obstacle_hotspots(
        self,
        region_id: Optional[str] = None,
        now_ts: Optional[float] = None,
    ) -> List[DynamicObstacle]:
        clauses: List[str] = []
        params: List[Any] = []
        if region_id is not None:
            clauses.append('region_id = ?')
            params.append(str(region_id))
        if now_ts is not None:
            clauses.append('(expires_at IS NULL OR expires_at > ?)')
            params.append(float(now_ts))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        with self._lock:
            rows = self._require_conn().execute(
                f'SELECT * FROM obstacle_hotspots {where} ORDER BY created_at ASC',
                params,
            ).fetchall()
        out: List[DynamicObstacle] = []
        for r in rows:
            out.append(
                DynamicObstacle(
                    obstacle_id=str(r['obstacle_id']),
                    region_id=str(r['region_id']),
                    center=WorldCoord(
                        region_id=str(r['region_id']),
                        x=float(r['x']),
                        y=float(r['y']),
                        coord_space='world',
                    ),
                    radius_world=float(r['radius_world']),
                    penalty_cost=float(r['penalty_cost']),
                    is_hard_block=bool(r['is_hard_block']),
                    reason=str(r['reason']),
                    created_at=float(r['created_at']),
                    expires_at=float(r['expires_at']) if r['expires_at'] is not None else None,
                )
            )
        return out

    # ---------------- replan_events ----------------

    def add_replan_event(
        self,
        region_id: str,
        trigger_reason: str,
        old_target_id: Optional[str] = None,
        new_target_id: Optional[str] = None,
        timestamp: Optional[float] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> int:
        ts = float(time.time() if timestamp is None else timestamp)
        details_json = json.dumps(details or {}, ensure_ascii=False)
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO replan_events (
                    region_id, trigger_reason, old_target_id, new_target_id, timestamp, details_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(region_id),
                    str(trigger_reason),
                    str(old_target_id) if old_target_id is not None else None,
                    str(new_target_id) if new_target_id is not None else None,
                    ts,
                    details_json,
                ),
            )
            return int(cur.lastrowid)

    def list_replan_events(
        self,
        region_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            if region_id is not None:
                rows = self._require_conn().execute(
                    'SELECT * FROM replan_events WHERE region_id = ? ORDER BY event_id DESC LIMIT ?',
                    (str(region_id), int(limit)),
                ).fetchall()
            else:
                rows = self._require_conn().execute(
                    'SELECT * FROM replan_events ORDER BY event_id DESC LIMIT ?',
                    (int(limit),),
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item['details'] = json.loads(item.get('details_json') or '{}')
            out.append(item)
        return out
