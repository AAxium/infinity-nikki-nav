"""独立导航指令信箱。"""
import json
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAV_CONTROL_INBOX = ROOT / 'cache' / 'nav_control_inbox.json'

_INBOX_LOCK = threading.RLock()
_REPLACE_MAX_RETRIES = 8
_REPLACE_RETRY_BASE_SEC = 0.005


def _read_existing_commands(path: Path) -> list[dict]:
    for attempt in range(_REPLACE_MAX_RETRIES):
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(raw, dict) and isinstance(raw.get('commands'), list):
                return [c for c in raw['commands'] if isinstance(c, dict)]
            if isinstance(raw, list):
                return [c for c in raw if isinstance(c, dict)]
            return []
        except PermissionError:
            if attempt + 1 < _REPLACE_MAX_RETRIES:
                time.sleep(_REPLACE_RETRY_BASE_SEC * (attempt + 1))
                continue
            return []
        except Exception:
            return []
    return []


def _atomic_replace_with_retry(tmp_path: Path, target_path: Path) -> None:
    last_exc: Exception | None = None
    for attempt in range(_REPLACE_MAX_RETRIES):
        try:
            os.replace(tmp_path, target_path)
            return
        except (PermissionError, OSError) as exc:
            last_exc = exc
            if attempt + 1 < _REPLACE_MAX_RETRIES:
                time.sleep(_REPLACE_RETRY_BASE_SEC * (attempt + 1))
                continue
            raise
    if last_exc is not None:
        raise last_exc


def _enqueue_nav_command(action, payload=None, inbox_path=None):
    """线程安全地原子追加一条独立导航控制指令到指令信箱 JSON，供 AutonomousCollectorApp.tick() 实时消费。"""
    path = Path(inbox_path) if inbox_path is not None else NAV_CONTROL_INBOX
    path.parent.mkdir(parents=True, exist_ok=True)
    with _INBOX_LOCK:
        existing = _read_existing_commands(path)
        entry = dict(
            id=uuid.uuid4().hex[:12],
            action=str(action),
            payload=dict(payload or {}),
            created_at=datetime.now().isoformat(timespec='seconds'),
            created_ts=time.time(),
        )
        existing.append(entry)
        tmp_path = path.with_name(f'.{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp')
        try:
            tmp_path.write_text(
                json.dumps(dict(commands=existing), ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
            _atomic_replace_with_retry(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return entry


def nav_start(target_counts, allowed_regions=None, inbox_path=None):
    """向独立动态采集引擎下发多材料采集启动指令。"""
    if not isinstance(target_counts, dict) or not target_counts:
        return False, 'target_counts 必须为非空字典', None
    cleaned = {}
    for k, v in target_counts.items():
        if not str(k).strip() or int(v) <= 0:
            return False, f'无效配额项: {k}={v}', None
        cleaned[str(k).strip()] = int(v)
    payload = dict(target_counts=cleaned)
    if allowed_regions is not None:
        payload['allowed_regions'] = [str(r) for r in allowed_regions]
    cmd = _enqueue_nav_command('nav_start', payload=payload, inbox_path=inbox_path)
    return True, '已下发独立动态采集启动指令', cmd


def nav_stop(reason='CONSOLE_STOP', inbox_path=None):
    """向独立动态采集引擎下发受控停止指令。"""
    cmd = _enqueue_nav_command('nav_stop', payload=dict(reason=str(reason)), inbox_path=inbox_path)
    return True, '已下发独立动态采集停止指令', cmd


def nav_emergency_stop(reason='CONSOLE_ESTOP', inbox_path=None):
    """向独立动态采集引擎下发物理级急停指令（消费后立即触发 SafetyGuard 急停与全键释放）。"""
    cmd = _enqueue_nav_command('nav_emergency_stop', payload=dict(reason=str(reason)), inbox_path=inbox_path)
    return True, '已下发独立动态采集急停指令', cmd
