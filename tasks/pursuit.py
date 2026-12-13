"""追寻卡识别与四页能力轮盘预选。预选与执行共用识别及验收。"""

import json
from pathlib import Path

from tasks.route_graph import RouteGraph
from tasks.visual_flow import KEYS, compile_steps, execute

KNOWLEDGE = json.loads(
    (Path(__file__).resolve().parents[1] / 'routes/pursuit.json').read_text(encoding='utf8')
)
ROUTES = {name: tuple(data['abilities']) for name, data in KNOWLEDGE['routes'].items()}


def _templates(spec, ability):
    names = spec.get(ability, [])
    return [names] if isinstance(names, str) else names


def _stable(device, read, label, *, dwell=0):
    deadline = device.now() + 3
    since = device.now()
    previous = None
    while device.now() < deadline:
        frame = device.frame()
        value = read(frame)
        if value != previous:
            since = device.now()
        if value is not None and value == previous and since + dwell <= device.now() <= deadline:
            return value, frame
        previous = value
        device.pause()
    raise TimeoutError(f'未确认{label}')


def _control(spec, markers):
    if set(spec) == {'key'} and spec['key'] in KEYS:
        return {'action': 'key', **spec}
    if set(spec) == {'target'} and spec['target'] in markers.regions:
        return {'action': 'click', 'point': markers.regions[spec['target']][2], **spec}
    raise ValueError('需要标定轮盘按键或按钮')


def _send(device, markers, frame, action):
    if 'target' in action and not markers.matches(frame, action['target']):
        raise ValueError('未识别轮盘按钮')
    device.send(action)


def _controls(spec, markers, ability):
    pages = spec['pages']
    slots = spec['slots']
    if not isinstance(pages, list) or len(pages) != 4 or len(set(pages)) != 4:
        raise ValueError('需要四个不同的轮盘页标记')
    icon, equipped = (_templates(spec[k], ability) for k in ('icons', 'equipped'))
    if not icon or not equipped or set(icon).intersection(equipped):
        raise ValueError(f'请分别标定{ability}的轮盘图标与已装备状态')
    if 'loaded' in spec and spec['loaded'] not in markers.regions:
        raise ValueError('缺少轮盘加载完成标记')
    if (
        not slots
        or not isinstance(slots, list)
        or any(name not in markers.regions for name in [*icon, *equipped, *pages, *slots])
    ):
        raise ValueError('缺少轮盘标记')
    context = [*spec['cards'], *icon, *pages, *spec.get('switch_at', {}).values()]
    context.extend(spec[k] for k in ('ready', 'loaded') if k in spec)
    for status in equipped:
        for other in context:
            markers.require_independent([status, other])
    # 用标定框中心定位槽位，在每个槽位上匹配同一个能力图标。
    points = [markers.regions[name][2] for name in slots]
    opening = _control(spec['open'], markers)
    if spec.get('hold'):
        if opening['action'] != 'key':
            raise ValueError('长按模式需要配置按键')
        opening['action'] = 'hold'
    advance = _control(spec['next'], markers)
    if opening['action'] == 'hold' and opening['key'] == advance.get('key'):
        raise ValueError('翻页键与长按键冲突')

    return pages, icon, equipped, points, opening, advance


def _equip(spec, markers, device, card, ability, log, *, waypoint=None):
    pages, icon, equipped, points, opening, advance = _controls(spec, markers, ability)

    def ready(frame):
        if waypoint is not None:
            if not markers.matches(frame, waypoint):
                return None
        elif 'enter' in spec:
            if not markers.matches(frame, spec['ready']):
                return None
        else:
            current = markers.read(frame, spec['cards'], pending=True)
            if current is None:
                return None
            if current != card:
                raise ValueError('追寻卡已变化')
        return any(markers.matches(frame, name) for name in equipped)

    active, frame = _stable(device, ready, '当前装备')
    if active:
        log(f'{ability} 已装备')
        return
    _send(device, markers, frame, opening)
    seen = set()
    last = None

    def scan(frame):
        if 'loaded' in spec and not markers.matches(frame, spec['loaded']):
            return None
        visible = [p for p in pages if markers.matches(frame, p)]
        if len(visible) > 1:
            raise ValueError('轮盘页识别冲突')
        if not visible or visible[0] == last:
            return None
        hits = tuple(pt for pt in points if any(markers.matches(frame, name, center=pt) for name in icon))
        return visible[0], hits

    for index in range(4):
        (page, hits), frame = _stable(
            device, scan, '轮盘翻页及图标', dwell=0.13 if 'loaded' in spec else 0.24
        )
        if page in seen:
            raise ValueError('轮盘重复，停止翻页')
        seen.add(page)
        last = page
        log(f'轮盘 {pages.index(page) + 1} · 查找{ability}')
        if len(hits) > 1:
            raise ValueError('能力图标匹配多个槽位')
        if hits:
            _send(device, markers, frame, {'action': 'click', 'point': hits[0]})
            device.release()
            _stable(
                device,
                lambda f: (
                    True
                    if any(markers.matches(f, name) for name in equipped)
                    and not any(markers.matches(f, p) for p in pages)
                    else None
                ),
                f'{ability}装备结果',
            )
            log(f'已确认装备{ability}')
            return
        if index < 3:
            _send(device, markers, frame, advance)
    raise ValueError(f'四个轮盘均未找到{ability}，请检查套装或图标标定')


def pursue(config, markers, device, log=print, *, prepare_only=False, require_run=False):
    spec = config['pursuit']
    try:
        card, _ = _stable(device, lambda f: markers.read(f, spec['cards'], pending=True), '追寻路线')
        if card not in ROUTES:
            raise ValueError(f'未知追寻路线：{card}')
        abilities = ROUTES[card]
        log(f'{card} · ' + (' → '.join(abilities) or '暂无已确认的套装需求'))
        routes = spec.get('steps')
        equipment = {}
        for ability, waypoint in spec.get('switch_at', {}).items():
            if ability not in KNOWLEDGE['abilities'] or waypoint not in markers.regions:
                raise ValueError('途中换装的能力或地标无效')
            _controls(spec, markers, ability)
            equipment[ability] = lambda a=ability, w=waypoint: _equip(
                spec, markers, device, card, a, log, waypoint=w
            )
        graph = None
        graphs = spec.get('graphs', {})
        if not prepare_only and card in graphs:
            graph = RouteGraph(graphs[card], markers, config.get('bindings', {}), equipment=equipment)
        steps = []
        if routes is not None and not prepare_only and graph is None:
            raw = routes.get(card)
            if not isinstance(raw, list) or not raw:
                raise ValueError(f'{card} 缺少执行路线')
            steps = compile_steps(raw, markers, config.get('bindings', {}), equipment=equipment)
        running = bool(steps or graph)
        if (require_run or (graphs and not prepare_only)) and not running:
            raise ValueError(f'{card} 缺少标定步骤，未执行')
        checks = spec.get('checks', {}).get(card, {})
        if running:
            for key in ('region', 'finish', 'pickup'):
                if checks.get(key) not in markers.regions:
                    raise ValueError(f'{card} 缺少区域、拾取或完成标记 {key}')
            markers.require_independent([checks[k] for k in ('region', 'finish', 'pickup')])
            for node in KNOWLEDGE['routes'][card]['nodes']:
                if checks.get(node) not in markers.regions:
                    raise ValueError(f'缺少节点标定 {node}')
            required = [checks[k] for k in KNOWLEDGE['routes'][card]['nodes']]
            if required:
                _stable(
                    device,
                    lambda f: True if all(markers.matches(f, n) for n in required) else None,
                    '能力节点',
                )
        if abilities:
            _controls(spec, markers, abilities[0])
        if 'enter' in spec:
            if spec.get('ready') not in markers.regions:
                raise ValueError('需要标定轮盘打开前的就绪画面')
            enter = compile_steps(spec['enter'][card], markers, {})
            if not enter or any(step['action'] not in ('click', 'key', 'wait') for step in enter):
                raise ValueError('追寻卡退出步骤错误')
            if not any(
                name in enter[0]['before'] and value == card for name, value in spec['cards'].items()
            ):
                raise ValueError('退出前需要核对追寻卡')
            execute(enter, markers, device, log)
        if abilities:
            log(f'预选能力 · {abilities[0]}')
            _equip(spec, markers, device, card, abilities[0], log)
        if running:

            def at_start(frame):
                if not markers.matches(frame, checks['region']):
                    return None
                if markers.matches(frame, checks['pickup']) or markers.matches(frame, checks['finish']):
                    raise ValueError('出发前已有拾取或完成标记，无法证明本次增量')
                return True

            _stable(device, at_start, '路线区域')
            if graph:
                graph.travel(markers, device, log, _stable)
            else:
                execute(steps, markers, device, log)
            _stable(
                device,
                lambda f: (
                    True if all(markers.matches(f, checks[k]) for k in ('pickup', 'finish')) else None
                ),
                '拾取和追寻完成',
            )
            log('已核对拾取和追寻完成画面')
        return card, abilities
    finally:
        device.release()
