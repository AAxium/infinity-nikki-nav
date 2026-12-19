"""追寻卡识别与四页能力轮盘预选。预选与执行共用识别及验收。"""

import json
import math
from pathlib import Path

from tasks.route_graph import RouteGraph
from tasks.visual_flow import KEYS, compile_steps, execute

KNOWLEDGE = json.loads(
    (Path(__file__).resolve().parents[1] / 'routes/pursuit.json').read_text(encoding='utf8')
)
ROUTES = {name: tuple(data['abilities']) for name, data in KNOWLEDGE['routes'].items()}


def read_timing(directory, frame_count):
    stamps = json.loads((directory / 'timestamps.json').read_text(encoding='utf-8-sig'))
    if (not isinstance(stamps, list) or not stamps or len(stamps) != frame_count
            or any(type(s) not in (float, int) or not math.isfinite(s) or s < 0 for s in stamps)
            or any(a >= b for a, b in zip(stamps, stamps[1:]))):
        raise ValueError('PNG 帧与单调递增的时间戳不匹配')
    return stamps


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

    def active_ability(frame):
        if not any(markers.matches(frame, name) for name in equipped):
            return False
        for other in spec['equipped']:
            if other == ability:
                continue
            for name in _templates(spec['equipped'], other):
                if name in markers.regions and markers.matches(frame, name):
                    raise ValueError(f'当前能力识别冲突：{ability} / {other}')
        return True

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
        return active_ability(frame)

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
                    if not any(markers.matches(f, p) for p in pages)
                    and active_ability(f)
                    else None
                ),
                f'{ability}装备结果',
            )
            log(f'已确认装备{ability}')
            return
        if index < 3:
            _send(device, markers, frame, advance)
    raise ValueError(f'四个轮盘均未找到{ability}，请检查能力解锁状态或轮盘图标标定')


def _compile_route(config, markers, card, switch, *, prepare_only=False, require_run=True):
    spec = config['pursuit']
    if card not in ROUTES:
        raise ValueError(f'未知追寻路线：{card}')
    abilities = ROUTES[card]
    enter, required = [], []
    routes = spec.get('steps')
    equipment = {}
    for ability, waypoint in spec.get('switch_at', {}).items():
        if ability not in KNOWLEDGE['abilities'] or waypoint not in markers.regions:
            raise ValueError('途中切换的能力或地标无效')
        _controls(spec, markers, ability)
        equipment[ability] = lambda a=ability, w=waypoint: switch(a, w)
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
    counts = {}
    if (graph and graph.order) or any('checkpoint' in step for step in steps):
        expected = [g['last'] for g in KNOWLEDGE['routes'][card]['replay']['groups']]
        if expected[-1] != 40:
            expected.append(40)
        actual = (sorted(graph.checkpoints.values()) if graph else
                  [step['checkpoint'] for step in steps if 'checkpoint' in step])
        if any(type(k) is not int for k in actual) or actual != expected:
            raise ValueError(f'{card} 计数节点缺失或乱序，需要 {expected}')
        counts = {f'count/{k}': k for k in [0, *expected]}
        for name in counts:
            if name not in markers.regions:
                raise ValueError(f'缺少计数标记 {name}')
        boxes = {tuple((s.start, s.stop) for s in markers.regions[n][0]) for n in counts}
        if len(boxes) != 1:
            raise ValueError('同一条路线的计数标记必须框选相同区域')
        markers.require_independent([*counts, checks['finish'], checks['pickup'], checks['region']])
    return abilities, enter, required, steps, graph, checks, counts


def _section_route(config, markers, card):
    from tasks.pursuit_sections import SectionRoute
    if card not in ROUTES or card != config['pursuit']['area']:
        raise ValueError('分段配置的分区不符')
    return SectionRoute(config, markers, KNOWLEDGE['routes'][card])


def preflight(config, markers, card):
    """Compile without a device. No frame capture or input is possible here."""
    spec = config['pursuit']
    if 'sections' in spec:
        route = _section_route(config, markers, card)
        return dict(area=card, capacities=route.capacities, missing_counts=route.missing,
                    navigation=route.guide is not None, steps=sum(len(s or []) for r in route.routes for s in r))
    cards = spec['cards']
    if card not in cards.values() or any(name not in markers.regions for name in cards):
        raise ValueError(f'{card} 追寻卡标记不完整')
    markers.require_independent(list(cards))
    abilities, _, _, steps, graph, _, counts = _compile_route(config, markers, card, None)
    return dict(area=card, abilities=abilities, steps=len(steps),
                graph_nodes=len(graph.nodes) if graph else 0, checkpoints=list(counts.values()))


def _counter_verifier(counts, markers, device, log):
    def verify(k):
        def read(frame):
            value = markers.read(frame, counts, numeric=True, pending=True)
            return True if value == k else None

        _stable(device, read, f'结晶计数 {k}/40')
        log(f'结晶计数已确认 {k}/40')

    return verify


def _run_counted_steps(steps, verify, markers, device, log):
    start = 0
    for index, step in enumerate(steps, 1):
        if 'checkpoint' in step:
            execute(steps[start:index], markers, device, log)
            verify(step['checkpoint'])
            start = index
    if start < len(steps):
        execute(steps[start:], markers, device, log)


def pursue(config, markers, device, log=print, *, prepare_only=False, require_run=False):
    spec = config['pursuit']
    try:
        if 'sections' in spec:
            if prepare_only:
                raise ValueError('分段补跑请先手动进入挑战并准备能力')
            card = spec['area']
            _section_route(config, markers, card).run(device, log, _stable)
            return card, ROUTES[card]
        card, _ = _stable(device, lambda f: markers.read(f, spec['cards'], pending=True), '追寻路线')

        def switch(ability, waypoint):
            _equip(spec, markers, device, card, ability, log, waypoint=waypoint)

        abilities, enter, required, steps, graph, checks, counts = _compile_route(
            config, markers, card, switch, prepare_only=prepare_only, require_run=require_run
        )
        running = bool(steps or graph)
        log(f'{card} · ' + (' → '.join(abilities) or '暂无已确认的能力需求'))
        if required:
            _stable(device, lambda f: True if all(markers.matches(f, n) for n in required) else None,
                    '能力节点')
        if enter:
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
            verify = _counter_verifier(counts, markers, device, log) if counts else None
            if verify:
                verify(0)
            if graph:
                graph.travel(markers, device, log, _stable, verify=verify)
            elif counts:
                _run_counted_steps(steps, verify, markers, device, log)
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
