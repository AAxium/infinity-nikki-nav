"""朝夕心愿的离线规划。输入均由玩家提供，不读取游戏或执行操作。"""
from tasks.planner import fastest_plan

TARGET = 500
EXCHANGE_UNIT = 10
KINDS = {
    'task': '普通任务',
    'sweep': '副本扫荡',
    'energy': '消耗体力',
    'done': '已完成',
    'unavailable': '暂不可做',
}


def _number(value, label, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f'{label}须为不小于 {minimum} 的整数')
    return value


def validate_daily(data):
    if not isinstance(data, dict):
        raise ValueError('日常数据须为 JSON 对象')
    _number(data.get('score'), '当前积分')
    _number(data.get('energy'), '现有体力')
    if 'stock_units' in data:
        _number(data['stock_units'], '当前材料可兑换份数')
    _number(data.get('exchange_seconds'), '兑换预计秒数', 1)
    wishes = data.get('wishes')
    if not isinstance(wishes, list) or len(wishes) != 6:
        raise ValueError('请完整填写今天的六项心愿')
    names = set()
    completed_score = 0
    for i, wish in enumerate(wishes, 1):
        label = f'第 {i} 项'
        if not isinstance(wish, dict):
            raise ValueError(f'{label}须为 JSON 对象')
        name = wish.get('name')
        if not isinstance(name, str) or not name.strip() or name != name.strip() or name in names:
            raise ValueError(f'{label}名称为空、与其他心愿重复或包含首尾空格')
        names.add(name)
        kind = wish.get('kind')
        if not isinstance(kind, str) or kind not in KINDS:
            raise ValueError(f'{label}类型无效')
        points = _number(wish.get('points'), label + '积分', 1)
        if kind == 'done':
            completed_score += points
        for key, field, needed in (
            ('seconds', '预计秒数', kind in ('task', 'sweep')),
            ('energy', '体力', kind in ('sweep', 'energy')),
        ):
            amount = _number(wish.get(key, 0), label + field, int(needed))
            if not needed and amount:
                raise ValueError(f'{label}无需填写{field}')
    if data['score'] < min(TARGET, completed_score):
        raise ValueError('当前积分低于已完成心愿的积分之和，请核对')


def plan_daily(data):
    """按至多一次扫荡分组穷举。扫荡和兑换共享体力进度，不重复算分。"""
    validate_daily(data)
    wishes = data['wishes']
    score, energy = data['score'], data['energy']
    points = {w['name']: w['points'] for w in wishes}
    tasks = [w for w in wishes if w['kind'] == 'task']
    tasks.sort(key=lambda w: (w['seconds'], -w['points']))
    sweeps = [w for w in wishes if w['kind'] == 'sweep' and w['energy'] <= energy]
    thresholds = [w for w in wishes if w['kind'] == 'energy']

    def credit(spent):
        return [w['name'] for w in thresholds if w['energy'] <= spent]

    candidates = []
    max_score = score
    for sweep in [None, *sweeps]:
        reserve = sweep['energy'] if sweep else 0
        affordable = (energy - reserve) // EXCHANGE_UNIT
        exchange = min(affordable, data.get('stock_units', affordable))
        leftover = energy - reserve - exchange * EXCHANGE_UNIT
        available = reserve + exchange * EXCHANGE_UNIT
        earned = credit(reserve)
        if sweep:
            earned.append(sweep['name'])
        initial = score + sum(points[name] for name in earned)
        actions = [dict(name=w['name'], seconds=w['seconds'], covers=[w['name']]) for w in tasks]
        extra = [name for name in credit(available) if name not in earned]
        if extra:
            # None 仅作内部兑换动作标识，避免与用户输入的心愿名称冲突。
            actions.append(dict(name=None, seconds=data['exchange_seconds'], covers=extra))
        max_score = max(max_score, initial + sum(w['points'] for w in tasks)
                        + sum(points[name] for name in extra))
        for plan in fastest_plan(points, initial, actions, target=TARGET, energy=0):
            steps = []
            if sweep:
                steps.append('扫荡 · ' + sweep['name'])
            steps.extend(name for name in plan['actions'] if name is not None)
            if None in plan['actions']:
                steps.append(f'兑换闪亮泡泡 × {exchange} 份')
            candidates.append(dict(
                steps=steps, score=plan['score'],
                sweep_name=sweep['name'] if sweep else None,
                task_names=[name for name in plan['actions'] if name is not None],
                energy_credit=credit(available if None in plan['actions'] else reserve),
                seconds_estimate=plan['seconds_estimate'] + (sweep['seconds'] if sweep else 0),
                sweep_reserve=reserve, exchange_units=exchange,
                exchange_energy=available - reserve, leftover_energy=leftover,
                exchange_before_target=None in plan['actions'],
            ))

    candidates.sort(key=lambda p: (p['seconds_estimate'], p['sweep_reserve'], len(p['steps'])))
    return dict(
        status='already_complete' if score >= TARGET else 'ready' if candidates else 'unreachable',
        target=TARGET, current_score=score, max_score=max_score,
        best=candidates[0] if candidates else None,
        feasible_count=len(candidates),
    )


def describe_plan(report):
    best = report['best']
    if not best:
        return f"目前最多可达 {report['max_score']} 分，未达到 {TARGET} 分。请核对任务和可用体力。"
    steps = ' → '.join(best['steps']) or '已达满奖，无需追加任务'
    if best['energy_credit']:
        steps += '\n同时完成　' + '、'.join(best['energy_credit'])
    when = '已计入满奖估时' if best['exchange_before_target'] else '未计入满奖估时'
    return (
        f"{steps}\n"
        f"积分 {report['current_score']} → {best['score']}　预计 {best['seconds_estimate']} 秒\n"
        f"扫荡预留 {best['sweep_reserve']} 体力，泡泡兑换可用 {best['exchange_energy']} 体力"
        f"（{best['exchange_units']} 份，{when}），剩余 {best['leftover_energy']} 体力。"
    )
