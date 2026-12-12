"""独立导航指令信箱。"""
import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAV_CONTROL_INBOX = ROOT / 'cache' / 'nav_control_inbox.json'


def _enqueue_nav_command(action, payload=None, inbox_path=None):
    """原子追加一条独立导航控制指令到指令信箱 JSON，供 AutonomousCollectorApp.tick() 实时消费。"""
    path = Path(inbox_path) if inbox_path is not None else NAV_CONTROL_INBOX
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(raw, dict) and isinstance(raw.get('commands'), list):
                existing = [c for c in raw['commands'] if isinstance(c, dict)]
            elif isinstance(raw, list):
                existing = [c for c in raw if isinstance(c, dict)]
        except Exception:
            existing = []

    entry = dict(
        id=uuid.uuid4().hex[:12],
        action=str(action),
        payload=dict(payload or {}),
        created_at=datetime.now().isoformat(timespec='seconds'),
        created_ts=time.time(),
    )
    existing.append(entry)
    tmp_path = path.with_suffix(path.suffix + f'.{os.getpid()}.tmp')
    tmp_path.write_text(
        json.dumps(dict(commands=existing), ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    os.replace(tmp_path, path)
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
