"""独立导航遥测与历史状态读取。"""
import json
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / 'logs'
CONFIGS = ROOT / 'configs'

def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except Exception:
        return None


def _iso(ts):
    """Unix 秒或已存在的字符串 -> ISO 本地时间。"""
    if ts is None:
        return None
    if isinstance(ts, str):
        return ts
    try:
        return datetime.fromtimestamp(float(ts)).isoformat(timespec='seconds')
    except Exception:
        return None


def _age(ts):
    try:
        return round(time.time() - float(ts), 1)
    except Exception:
        return None


def _rel_to_root(path_str):
    if not path_str:
        return None
    try:
        p = Path(path_str).resolve()
        return str(p.relative_to(ROOT.resolve())).replace('\\', '/')
    except Exception:
        return None


def v3_params():
    """读取 configs/v34_nav_params.json 关键运行参数（只读展示）。"""
    path = CONFIGS / 'v34_nav_params.json'
    raw = _read_json(path)
    if not isinstance(raw, dict):
        return dict(available=False, path='configs/v34_nav_params.json')
    return dict(
        available=True,
        path='configs/v34_nav_params.json',
        version=raw.get('version'),
        source=raw.get('source'),
        steering=raw.get('steering') or {},
        pickup_isolation=raw.get('pickup_isolation') or {},
        safety_and_route=raw.get('safety_and_route') or {},
        map_open_policy=raw.get('map_open_policy') or {},
    )


def _latest_file_by_mtime(pattern):
    candidates = list(LOGS.glob(pattern))
    if not candidates:
        return None
    try:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    except Exception:
        return candidates[-1]


def v3_runtime_status():
    """聚合 V3 导航实时运行态、低频开图统计、camera_motion 退化率与安全熔断状态。"""
    control_dir = LOGS / 'control'
    estop_path = control_dir / 'emergency_stop.json'
    estop_raw = _read_json(estop_path)
    estop_active = bool(isinstance(estop_raw, dict) and estop_raw.get('active'))

    latest_snap = _latest_file_by_mtime('route_*/**/fault_snapshot.json') or _latest_file_by_mtime('route_*/*/fault_snapshot.json')
    latest_batch_path = _latest_file_by_mtime('route_batch/*/batch_summary.json')
    latest_batch = _read_json(latest_batch_path) if latest_batch_path else None

    state_path = control_dir / 'v3_runtime_state.json'
    live_raw = _read_json(state_path)
    source = None
    observed_at = None
    age_seconds = None

    if isinstance(live_raw, dict) and live_raw:
        source = 'logs/control/v3_runtime_state.json'
        observed_at = live_raw.get('updated_at')
        try:
            age_seconds = _age(state_path.stat().st_mtime)
        except Exception:
            age_seconds = None
        payload = dict(live_raw)
    else:
        latest_trial_path = _latest_file_by_mtime('route_trial/*/route_trial_summary.json')
        trial_raw = _read_json(latest_trial_path) if latest_trial_path else None
        if isinstance(trial_raw, dict):
            source = _rel_to_root(str(latest_trial_path))
            try:
                mtime = latest_trial_path.stat().st_mtime
                observed_at = _iso(mtime)
                age_seconds = _age(mtime)
            except Exception:
                pass
            m_stats = trial_raw.get('map_open_stats') or {}
            events = m_stats.get('events') or []
            last_ev = events[-1] if events else {}
            cm = trial_raw.get('camera_motion') or {}
            payload = dict(
                active=False,
                mode='single',
                route=trial_raw.get('route'),
                route_name=trial_raw.get('route_name'),
                station=trial_raw.get('station'),
                status=trial_raw.get('status') or 'idle',
                elapsed_s=trial_raw.get('elapsed_s'),
                waypoint=dict(
                    index=trial_raw.get('waypoints_reached', 0) + trial_raw.get('waypoints_skipped', 0),
                    total=trial_raw.get('waypoints_total', 0),
                    reached_count=trial_raw.get('waypoints_reached', 0),
                    skipped_count=trial_raw.get('waypoints_skipped', 0),
                ),
                pickup_isolation=dict(
                    state='IDLE',
                    locked_target=None,
                    last_reason='',
                    attempted=trial_raw.get('pickups_attempted', 0),
                    succeeded=trial_raw.get('pickups_succeeded', 0),
                ),
                camera_motion=dict(
                    total_steps=cm.get('total_steps', 0),
                    degraded_steps=cm.get('degraded_steps', trial_raw.get('degraded_events', 0)),
                    degraded_rate=cm.get('degraded_rate', 0.0),
                    last_reason=cm.get('last_reason', 'ok'),
                ),
                map_open=dict(
                    total_map_opens=m_stats.get('total_map_opens', 0),
                    teleport_map_opens=m_stats.get('teleport_map_opens', 0),
                    total_map_opens_including_teleport=m_stats.get('total_map_opens_including_teleport', 0),
                    avg_open_interval_s=m_stats.get('avg_open_interval_s'),
                    last_reason=m_stats.get('last_reason') or last_ev.get('reason'),
                    last_reason_zh=m_stats.get('last_reason_zh') or last_ev.get('reason_zh'),
                    reasons=m_stats.get('reasons') or {},
                    reasons_zh=m_stats.get('reasons_zh') or {},
                ),
                safety=dict(trial_raw.get('safety') or {}),
            )
        else:
            payload = dict(
                active=False,
                mode='idle',
                route=None,
                route_name=None,
                station=None,
                status='idle',
                elapsed_s=None,
                waypoint=dict(index=0, total=0, reached_count=0, skipped_count=0),
                pickup_isolation=dict(state='IDLE', locked_target=None, last_reason='', attempted=0, succeeded=0),
                camera_motion=dict(total_steps=0, degraded_steps=0, degraded_rate=None, last_reason=None),
                map_open=dict(
                    total_map_opens=0,
                    teleport_map_opens=0,
                    total_map_opens_including_teleport=0,
                    avg_open_interval_s=None,
                    last_reason=None,
                    last_reason_zh=None,
                    reasons={},
                    reasons_zh={},
                ),
                safety=dict(tripped=False, is_global_trip=False, trip_reason=None, release_all_keys_calls=0, fault_snapshot=None),
            )

    safety = dict(payload.get('safety') or {})
    safety['emergency_stop_active'] = estop_active
    safety['emergency_stop_info'] = estop_raw if estop_active else None
    if estop_active and not safety.get('tripped'):
        safety['tripped'] = True
        safety['is_global_trip'] = True
        safety['trip_reason'] = (estop_raw or {}).get('reason') or 'console_emergency_stop'

    snap_path = safety.get('fault_snapshot') or (str(latest_snap) if latest_snap else None)
    safety['fault_snapshot'] = snap_path
    safety['fault_snapshot_rel'] = _rel_to_root(snap_path)
    payload['safety'] = safety
    payload['source'] = source
    payload['observed_at'] = observed_at
    payload['age_seconds'] = age_seconds
    if isinstance(latest_batch, dict):
        payload['latest_batch'] = dict(
            batch_name=latest_batch.get('batch_name'),
            mode=latest_batch.get('mode'),
            status=latest_batch.get('status'),
            timestamp=latest_batch.get('timestamp'),
            routes_executed=latest_batch.get('routes_executed'),
            routes_requested=latest_batch.get('routes_requested'),
            overall_arrival_rate=latest_batch.get('overall_arrival_rate'),
            overall_pickup_success_rate=latest_batch.get('overall_pickup_success_rate'),
            total_map_opens=latest_batch.get('total_map_opens'),
            aborted_reason=latest_batch.get('aborted_reason'),
            source=_rel_to_root(str(latest_batch_path)),
        )
    else:
        payload['latest_batch'] = None
    return payload


NAV_TELEMETRY_FILE = ROOT / 'cache' / 'nav_runtime_telemetry.json'


def autonomous_nav_status(telemetry_path=None):
    """读取独立动态采集架构（core/app.py）原子落盘的 17 状态机运行遥测快照。"""
    path = Path(telemetry_path) if telemetry_path is not None else NAV_TELEMETRY_FILE
    now_iso = datetime.now().isoformat(timespec='seconds')
    raw = _read_json(path) if path.is_file() else None
    if not isinstance(raw, dict):
        return dict(
            available=False,
            schema_version='nav_runtime_v1',
            state='IDLE',
            collected_counts={},
            target_counts={},
            active_target_id=None,
            pose=None,
            confidence_level='LOST',
            replan_count=0,
            map_open_count=0,
            recovery_count=0,
            collections_succeeded=0,
            collections_depleted=0,
            collections_timeout=0,
            discovered_nodes_count=0,
            elapsed_sec=0.0,
            exit_reason='',
            dry_run=False,
            window_found=False,
            safety=dict(is_stopped=False, stop_reason=None),
            observed_at=now_iso,
            age_seconds=None,
            source=str(path),
        )

    safety = raw.get('safety') if isinstance(raw.get('safety'), dict) else {}
    return dict(
        available=True,
        schema_version=raw.get('schema_version', 'nav_runtime_v1'),
        state=raw.get('state', 'IDLE'),
        collected_counts=dict(raw.get('collected_counts') or {}),
        target_counts=dict(raw.get('target_counts') or {}),
        active_target_id=raw.get('active_target_id'),
        pose=raw.get('pose'),
        confidence_level=raw.get('confidence_level', 'LOST'),
        replan_count=int(raw.get('replan_count') or 0),
        map_open_count=int(raw.get('map_open_count') or 0),
        recovery_count=int(raw.get('recovery_count') or 0),
        collections_succeeded=int(raw.get('collections_succeeded') or 0),
        collections_depleted=int(raw.get('collections_depleted') or 0),
        collections_timeout=int(raw.get('collections_timeout') or 0),
        discovered_nodes_count=int(raw.get('discovered_nodes_count') or 0),
        elapsed_sec=float(raw.get('elapsed_sec') or 0.0),
        exit_reason=str(raw.get('exit_reason') or ''),
        dry_run=bool(raw.get('dry_run', False)),
        window_found=bool(raw.get('window_found', False)),
        safety=dict(
            is_stopped=bool(safety.get('is_stopped', False)),
            stop_reason=safety.get('stop_reason'),
        ),
        observed_at=raw.get('updated_at') or now_iso,
        age_seconds=_age(raw.get('updated_ts')),
        source=str(path),
    )


def build_dashboard_payload(telemetry_path=None):
    return dict(
        observed_at=datetime.now().isoformat(timespec='seconds'),
        autonomous_nav=autonomous_nav_status(telemetry_path),
        v3_status=v3_runtime_status(),
    )


snapshot = build_dashboard_payload
