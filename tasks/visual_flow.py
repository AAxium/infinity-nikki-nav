"""用固定区域的画面证据驱动短路线与朝夕心愿。回放和实机使用相同的判据。"""

import json
from pathlib import Path

import cv2
import numpy as np

from core.reference_frame import load_reference, load_source
from tasks.daily_plan import EXCHANGE_UNIT, plan_daily, validate_daily

ABILITIES = ('漂浮', '飞花滑翔', '变小', '变大', '黏黏爪')
KEYS = frozenset('0123456789QERTFGZXCV') | {'SPACE', 'ESC', 'TAB'}
DIRECTIONS = {'W': (0, 1), 'A': (-1, 0), 'S': (0, -1), 'D': (1, 0), '': (0, 0)}


image = load_reference


def _numeric_match(actual, expected):
    # 严格比较局部笔画，禁止大面积相同背景掩盖一个发生变化的数字。
    delta = cv2.absdiff(actual, expected).max(axis=2)
    return cv2.boxFilter(delta, cv2.CV_32F, (3, 3)).max() < 24


def _double(region):
    return tuple(slice(i.start * 2, i.stop * 2) for i in region)


class Markers:
    def __init__(self, root, definitions):
        self.regions = {}
        self.native = {}
        sources = {}
        for name, (filename, x, y, w, h) in definitions.items():
            if (
                not name
                or not all(type(v) is int for v in (x, y, w, h))
                or min(x, y) < 0
                or min(w, h) < 8
                or x + w > 960
                or y + h > 540
            ):
                raise ValueError(f'标记范围无效：{name}')
            if filename not in sources:
                sources[filename] = load_source(root / filename)
            region = np.s_[y : y + h, x : x + w]
            source = sources[filename]
            if source.shape[0] == 1080:
                self.native[name] = source[_double(region)].copy()
                patch = cv2.resize(self.native[name], (w, h), interpolation=cv2.INTER_AREA)
            else:
                patch = source[region].copy()
            if patch.std(axis=(0, 1)).max() < 12:
                raise ValueError(f'标记缺少纹理：{name}')
            self.regions[name] = (region, patch, (x + w // 2, y + h // 2))

    def matches(self, frame, name, *, center=None, numeric=False):
        region, patch, _ = self.regions[name]
        if center is not None:
            h, w = patch.shape[:2]
            x, y = center[0] - w // 2, center[1] - h // 2
            if x < 0 or y < 0 or x + w > 960 or y + h > 540:
                raise ValueError('图标超出槽位画面')
            region = np.s_[y : y + h, x : x + w]
        numeric = numeric or name.startswith(('count/', 'cost/', 'balance/'))
        if frame.shape[:2] == (1080, 1920):
            actual = frame[_double(region)]
            if numeric and name in self.native:
                patch = self.native[name]
            else:
                actual = cv2.resize(actual, patch.shape[1::-1], interpolation=cv2.INTER_AREA)
        else:
            actual = frame[region]
        if numeric and not _numeric_match(actual, patch):
            return False
        # 相关度排除轮廓变化，绝对差排除同形异色的禁用按钮。
        diff = cv2.absdiff(actual, patch)
        return (
            diff.mean() < 8
            and np.mean(diff > 40) < 0.015
            and cv2.matchTemplate(actual, patch, cv2.TM_CCOEFF_NORMED)[0, 0] >= 0.97
        )

    def same_evidence(self, a, b):
        """同一截图区域换名、裁边或轻微偏移，不能当作两份凭据。"""
        (ay, ax), pa, _ = self.regions[a]
        (by, bx), pb, _ = self.regions[b]
        x, y = max(ax.start, bx.start), max(ay.start, by.start)
        w, h = min(ax.stop, bx.stop) - x, min(ay.stop, by.stop) - y
        if w <= 0 or h <= 0 or w * h * 3 < 0.8 * min(pa.size, pb.size):
            return False
        left = pa[y - ay.start : y - ay.start + h, x - ax.start : x - ax.start + w]
        right = pb[y - by.start : y - by.start + h, x - bx.start : x - bx.start + w]
        return cv2.absdiff(left, right).mean() < 8

    def require_independent(self, names):
        for i, name in enumerate(names):
            for other in names[:i]:
                if self.same_evidence(name, other):
                    raise ValueError(f'标记必须独立，不能复用画面：{name} / {other}')

    def read(self, frame, choices, *, pending=False, numeric=False):
        hits = [value for name, value in choices.items() if self.matches(frame, name, numeric=numeric)]
        if not hits and pending:
            return None
        if not hits or any(value != hits[0] for value in hits[1:]):
            raise ValueError(f'画面识别不唯一：{list(choices)}，匹配 {len(hits)} 项')
        return hits[0]


def load_profile(path):
    path = Path(path)
    config = json.loads(path.read_text(encoding='utf-8-sig'))
    return config, Markers(path.parent, config['markers'])


def read_daily(spec, markers, frame):
    if len(spec['rows']) != 6:
        raise ValueError('需要六条心愿的标定数据')
    data = {field: markers.read(frame, spec[field], numeric=True) for field in ('score', 'energy')}
    if 'stock_units' in spec:
        data['stock_units'] = markers.read(frame, spec['stock_units'], numeric=True)
    data['exchange_seconds'] = spec['exchange_seconds']
    data['wishes'] = [markers.read(frame, choices) for choices in spec['rows']]
    validate_daily(data)
    return data


def daily_steps(data, recipes, markers=None):
    """使用结构化任务标识，避免从显示文字反推消费授权。"""
    best = plan_daily(data)['best']
    if not best:
        raise ValueError('无法达到满奖，停止执行')
    jobs = []
    if best['sweep_reserve']:
        jobs.append(('sweep', best['sweep_name'], 1, best['sweep_reserve']))
    jobs.extend(('task', name, 0, 0) for name in best['task_names'])
    if best['exchange_units']:
        jobs.append(('bubbles', '闪亮泡泡', best['exchange_units'], best['exchange_energy']))
    # 包括今天不执行的消费配方，普通任务和返回步骤也不能借用确认按钮。
    protected = {
        recipe[-1]['target']
        for key, recipe in recipes.items()
        if key.startswith(('sweep/', 'bubbles/')) and recipe and recipe[-1].get('action') == 'click'
    }
    payments = set()
    balance = data['energy']
    steps = []
    for kind, name, count, cost in jobs:
        key = f'{kind}/{name}'
        if key not in recipes:
            raise ValueError(f'缺少操作配置：{key}')
        recipe = recipes[key]
        if not isinstance(recipe, list) or not recipe:
            raise ValueError(f'空操作配置：{key}')
        for step in recipe:
            if step['action'] not in ('key', 'click', 'wait'):
                raise ValueError('日常步骤仅支持按键、定位点击和等待')
            steps.append(dict(step))
        if cost:
            if steps[-1]['action'] != 'click' or (kind == 'bubbles' and cost != EXCHANGE_UNIT * count):
                raise ValueError('消费须以画面确认按钮结束')
            # 不接受配置传入的余额、费用或数量，全部由当天最优方案派生。
            if any(s.get('target') == steps[-1]['target'] for s in recipe[:-1] if s['action'] == 'click'):
                raise ValueError('同一消费操作不得重复点击确认')
            payments.add(len(steps) - 1)
            steps[-1]['before'] = [
                *steps[-1]['before'],
                *(['stock/ready'] if kind == 'bubbles' else []),
                f'item/{name}',
                f'count/{count}',
                f'cost/{cost}',
                f'balance/{balance}',
            ]
            old = f'balance/{balance}'
            balance -= cost
            new = f'balance/{balance}'
            if markers is not None:
                # 前后可在同一位置显示，内容必须可区分。
                a, b = (markers.regions[n][1] for n in (old, new))
                if a.shape == b.shape and _numeric_match(a, b):
                    raise ValueError('消费前后余额模板不可区分')
            steps[-1]['before_blocked'] = [new]
            steps[-1]['after_blocked'] = [old]
            steps[-1]['after'] = [*steps[-1]['after'], f'balance/{balance}']
    if steps:
        for step in recipes.get('return', []):
            if step['action'] not in ('key', 'click', 'wait'):
                raise ValueError('返回心愿页的步骤无效')
            steps.append(dict(step))
        steps[-1]['after'] = [*steps[-1]['after'], 'full_reward']
    blocked = recipes.get('blocked', [])
    if not isinstance(blocked, list):
        raise TypeError('日常拦截标记必须为列表')
    for i, step in enumerate(steps):
        step['blocked'] = [*blocked, *step.get('blocked', [])]
        if i in payments:
            if markers is not None:
                markers.require_independent(list(dict.fromkeys(step['before'])))
            continue
        if step['action'] == 'click':
            target = step['target']
            for button in protected:
                if target == button or (markers is not None and markers.same_evidence(target, button)):
                    raise ValueError('普通步骤不能复用消费确认按钮')
        if step['action'] != 'wait':
            step['before_blocked'] = sorted(protected)
    return steps


def turn_delta(step):
    """相对鼠标输入单位，不是角度。限于实机测过的小幅水平范围。"""
    dx = step.get('dx')
    if type(dx) is not int or not 1 <= abs(dx) <= 72 or 'dy' in step:
        raise ValueError('水平转向需要非零整数 dx，绝对值最多 72，不支持 dy')
    return dx


def compile_steps(steps, markers, bindings, *, equipment=None):
    """执行首步前检查整条路线，包括最后的验收标记。"""
    result = []
    for raw in steps:
        step = dict(raw)
        action = step['action']
        if action == 'equip':
            if equipment is None or step['ability'] not in equipment:
                raise ValueError('缺少途中换装配置')
            step['switch'] = equipment[step['ability']]
        elif action not in ('ability', 'jump', 'glide', 'move', 'wait', 'click', 'key', 'turn'):
            raise ValueError(f'未知动作：{action}')
        for field in ('before', 'after'):
            names = step[field]
            if not isinstance(names, list) or not names or any(n not in markers.regions for n in names):
                raise ValueError(f'缺少画面标记：{field} {names}')
        if not set(step['after']).difference(step['before']):
            raise ValueError('操作后须有新的画面证据')
        if any(n not in markers.regions for n in step.get('blocked', ())):
            raise ValueError('缺少拦截画面标记')
        if action == 'turn':
            turn_delta(step)
            if not any(all(not markers.same_evidence(a, b) for b in step['before'])
                       for a in step['after']):
                raise ValueError('转向后需要不同的地标')
        elif action in ('ability', 'glide'):
            ability = step['ability']
            if ability not in ABILITIES or (action == 'glide' and ability not in ABILITIES[:2]):
                raise ValueError(f'能力不匹配：{ability}')
            if 'form' in step:
                old, new = step['form']
                if old == new or old not in step['before'] or new not in step['after']:
                    raise ValueError('形态切换必须标定切换前后的不同形态')
            binding = bindings[ability]
            step['key'] = binding[action] if isinstance(binding, dict) else binding
        elif action == 'jump':
            step['key'] = 'SPACE'
        elif action == 'click':
            if step['target'] not in step['before']:
                raise ValueError('点击目标必须在前置判据中')
            step['point'] = markers.regions[step['target']][2]
        if action in ('key', 'ability', 'glide', 'jump') and step['key'] not in KEYS:
            raise ValueError('未支持的按键')
        direction = step.get('direction', '')
        if (
            direction not in DIRECTIONS
            or (action == 'move' and not direction)
            or (direction and action not in ('move', 'jump', 'glide'))
        ):
            raise ValueError('无效移动方向')
        timeout = step.get('timeout', 3)
        if type(timeout) not in (int, float) or not 0.1 <= timeout <= (5 if direction else 20):
            raise ValueError('等待时间超出范围')
        result.append(step)
    return result


def _wait(step, markers, device, label, *, before):
    names = step['before' if before else 'after']
    deadline = device.now() + step.get('timeout', 3)
    previous = None
    while device.now() < deadline:
        frame = device.frame()
        blocked = step.get('blocked', ())
        if before:
            blocked = (*blocked, *step.get('before_blocked', ()))
        else:
            blocked = (*blocked, *step.get('after_blocked', ()))
        if any(markers.matches(frame, n) for n in blocked):
            raise ValueError(f'{label} 遇到禁止操作的画面')
        ready = all(markers.matches(frame, n) for n in names)
        done = before and all(markers.matches(frame, n) for n in step['after'])
        if ready and done:
            raise ValueError(f'{label} 前后状态冲突')
        if done and step['action'] in ('ability', 'equip'):
            state = 'skip'
        else:
            state = 'match' if ready else None
        if state and state == previous and device.now() <= deadline:
            return state
        previous = state
        device.pause()
    raise TimeoutError(f'{label} 未确认 {names}，已停止')


def execute(steps, markers, device, log=print):
    """每步只发一次输入。已就绪的能力可跳过，其他动作不推测成功。"""
    try:
        for index, step in enumerate(steps, 1):
            label = f'{index} {step["action"]} {step.get("ability", "")}'
            if _wait(step, markers, device, label, before=True) == 'skip':
                log(label + ' 已就绪')
                continue
            log(label + ' → ' + str(step['after']))
            if step['action'] == 'equip':
                step['switch']()
            elif step['action'] != 'wait':
                device.send(step)
            _wait(step, markers, device, label, before=False)
            device.release()
    finally:
        device.release()
