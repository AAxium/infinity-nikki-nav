"""追寻卡识别与四页能力轮盘预选。只装备起始能力，不发动技能。"""

from tasks.visual_flow import KEYS, compile_steps, execute

# 对应跟跑手册里的首次使用顺序，不计可选能力和场景互动。
ROUTES = {
    '纪念山地': (),
    '栖愿遗迹': (),
    '心愿洞窟': ('漂浮', '变小'),
    '花树高地': (),
    '花田民居': ('飞花滑翔',),
    '落石谷': ('飞花滑翔',),
    '星空钓场': ('飞花滑翔', '漂浮'),
    '花焰群岛遗迹区': ('飞花滑翔',),
    '布灵村': ('飞花滑翔',),
    '菇菇聚落': ('变大', '漂浮', '黏黏爪'),
    '蜗牛农场': ('黏黏爪', '漂浮'),
    '迷雾森林': ('变大',),
    '万相境彩魇城': (),
    '埋骨地': (),
    '乐佳朵街区': (),
    '蒂多尼村': (),
    '表达之冠': ('漂浮',),
}
OUTFITS = {
    '漂浮': '轻盈泡泡',
    '飞花滑翔': '飞花的追忆',
    '变小': '迷你星芒',
    '变大': '森野茸裔',
    '黏黏爪': '掠影飞梭',
}


def _stable(device, read, label):
    deadline = device.now() + 3
    previous = None
    while device.now() < deadline:
        frame = device.frame()
        value = read(frame)
        if value is not None and value == previous and device.now() <= deadline:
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


def _equip(spec, markers, device, card, ability, log):
    pages = spec['pages']
    slots = spec['slots']
    if not isinstance(pages, list) or len(pages) != 4 or len(set(pages)) != 4:
        raise ValueError('需要四个不同的轮盘页标记')
    icon, equipped = spec['icons'].get(ability), spec['equipped'].get(ability)
    if not icon or not equipped or icon == equipped:
        raise ValueError(f'请分别标定{ability}的轮盘图标与已装备状态')
    if 'loaded' in spec and spec['loaded'] not in markers.regions:
        raise ValueError('缺少轮盘加载完成标记')
    if (
        not slots
        or not isinstance(slots, list)
        or any(name not in markers.regions for name in [icon, equipped, *pages, *slots])
    ):
        raise ValueError('缺少轮盘标记')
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

    def ready(frame):
        if 'enter' in spec:
            if not markers.matches(frame, spec['ready']):
                return None
        elif markers.read(frame, spec['cards']) != card:
            raise ValueError('追寻卡已变化')
        return markers.matches(frame, equipped)

    if 'enter' in spec:
        if spec.get('ready') not in markers.regions:
            raise ValueError('需要标定轮盘打开前的就绪画面')
        enter = compile_steps(spec['enter'][card], markers, {})
        if not enter or any(step['action'] not in ('click', 'key', 'wait') for step in enter):
            raise ValueError('追寻卡退出步骤错误')
        if not any(name in enter[0]['before'] and value == card for name, value in spec['cards'].items()):
            raise ValueError('退出前需要核对追寻卡')
        execute(enter, markers, device, log)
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
        hits = tuple(pt for pt in points if markers.matches(frame, icon, center=pt))
        return visible[0], hits

    for index in range(4):
        (page, hits), frame = _stable(device, scan, '轮盘翻页及图标')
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
                    if markers.matches(f, equipped) and not any(markers.matches(f, p) for p in pages)
                    else None
                ),
                f'{ability}装备结果',
            )
            log(f'已确认装备{ability}')
            return
        if index < 3:
            _send(device, markers, frame, advance)
    raise ValueError(f'四个轮盘均未找到{ability}，请检查套装或图标标定')


def pursue(config, markers, device, log=print, *, prepare_only=False):
    spec = config['pursuit']
    try:
        card, _ = _stable(device, lambda f: markers.read(f, spec['cards']), '追寻路线')
        if card not in ROUTES:
            raise ValueError(f'未知追寻路线：{card}')
        abilities = ROUTES[card]
        log(f'{card} · ' + (' → '.join(abilities) or '暂无已确认的套装需求'))
        routes = spec.get('steps')
        steps = []
        if routes is not None and not prepare_only:
            raw = routes.get(card)
            if not isinstance(raw, list) or not raw:
                raise ValueError(f'{card} 缺少执行路线')
            steps = compile_steps(raw, markers, config.get('bindings', {}))
        if abilities:
            first = abilities[0]
            log(f'预选{first} · {OUTFITS[first]}')
            _equip(spec, markers, device, card, first, log)
        if steps:
            execute(steps, markers, device, log)
            log(f'已核对 {len(steps)} 步画面结果')
        return card, abilities
    finally:
        device.release()
