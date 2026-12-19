"""挑战内从固定起点接手任意已有进度。按游戏分段读数选择往返路线。"""
from dataclasses import dataclass

from tasks.pursuit_navigation import GroundGuide
from tasks.pursuit_sight import SectionMarkers
from tasks.visual_flow import compile_steps, execute, _wait


@dataclass(frozen=True)
class Progress:
    total: int
    parts: tuple[int, ...]

    def next_section(self, capacities):
        if (len(self.parts) != len(capacities) or sum(self.parts) != self.total
                or any(not 0 <= n <= limit for n, limit in zip(self.parts, capacities))):
            raise ValueError('路段进度与总数不一致')
        return next((i for i, limit in enumerate(capacities) if self.parts[i] < limit), None)

    def check_forward(self, previous):
        if any(n < old for n, old in zip(self.parts, previous.parts)):
            raise ValueError('路段进度倒退，停止核对')


class _Full(Exception):
    """动作期间看到满额，先松键再核验。"""


class WatchedDevice:
    def __init__(self, device, route):
        self.base = device
        self.route = route
        self.now = device.now
        self.pause = device.pause
        self.release = device.release
        self.acted = False
        self.driving = ()

    def send(self, step):
        self.base.send(step)
        self.acted = True

    def frame(self):
        frame = self.base.frame()
        self.route.guard_frame(frame)
        if self.route.markers.matches(frame, 'count/40', numeric=True):
            self.release()
            if not self.acted:
                raise ValueError('首次动作前已满 40/40，未执行')
            raise _Full(frame)
        if self.route.markers.matches(frame, self.route.finish):
            raise ValueError('未核实 40/40 就出现了完成画面')
        if not self.route.markers.matches(frame, self.route.hud):
            raise ValueError('分段补跑期间挑战界面已消失')
        if any(self.route.markers.matches(frame, name) for name in self.driving):
            raise ValueError('平地导航遇到拦截画面')
        return frame


class SectionReader:
    """离线可用不完整的标定草稿试读。运行前还要校验全部动作、能力和回执。"""

    def __init__(self, spec, markers, *, scan_only=False):
        self.required = []
        self.scan_only = scan_only
        self.area = spec['area']
        self.hud = spec['hud']
        self.start = spec['start']
        self.finish = spec['finish']
        self.blocked = spec.get('blocked', [])
        if not isinstance(self.blocked, list) or any(n not in markers.regions for n in self.blocked):
            raise ValueError('缺少拦截画面标记')
        if not all(n in markers.regions for n in (self.hud, self.start)):
            raise ValueError('需要挑战界面和起点标记')
        if type(spec.get('trial_vision', False)) is not bool:
            raise ValueError('trial_vision 只能是布尔值')
        if spec.get('trial_vision'):
            markers = SectionMarkers(markers, spec)
            if self.start not in markers.landmarks:
                raise ValueError('实拍模式需要起点与小地图配对')
        elif spec.get('landmarks'):
            raise ValueError('配对小地图地标需要启用 trial_vision')
        self.markers = markers
        self.sections = spec['sections']
        if not isinstance(self.sections, list) or not self.sections:
            raise ValueError('缺少路段')
        self.capacities = tuple(s['capacity'] for s in self.sections)
        if any(type(n) is not int or n < 1 for n in self.capacities) or sum(self.capacities) != 40:
            raise ValueError('各路段上限必须为正整数且合计 40')
        self.limit = spec.get('max_no_progress', 2)
        if type(self.limit) is not int or not 1 <= self.limit <= 5:
            raise ValueError('连续无进展次数应在 1 到 5 之间')
        self.missing = {}
        self.total = self._field('count', 40)
        self.parts = [self._field(f'part/{i}', n) for i, n in enumerate(self.capacities, 1)]
        fields = [self.total, *self.parts]
        markers.require_independent([self.hud, self.start, *(next(iter(f)) for f in fields)])
        # 不允许从同一数字框读取两个不同字段，即使两个参考帧的数字不同。
        boxes = [markers.regions[next(iter(f))][0] for f in fields]
        for i, (y, x) in enumerate(boxes):
            for v, u in boxes[:i]:
                if max(x.start, u.start) < min(x.stop, u.stop) and max(y.start, v.start) < min(y.stop, v.stop):
                    raise ValueError('总数与路段计数框不得重叠')

    def _field(self, prefix, limit):
        names = {f'{prefix}/{n}': n for n in range(limit+1)}
        values = {k: n for k, n in names.items() if k in self.markers.regions}
        if not values or (not self.scan_only and (limit not in values.values() or len(values) < 2)):
            raise ValueError(f'{prefix} 至少需要满额和一个未满读数')
        boxes = {tuple((s.start, s.stop) for s in self.markers.regions[k][0]) for k in values}
        if len(boxes) != 1:
            raise ValueError(f'{prefix} 每个读数必须使用同一截图框')
        if len({self.markers.regions[k][1].tobytes() for k in values}) != len(values):
            raise ValueError(f'{prefix} 不同读数复用了同一模板')
        if len(values) != len(names):
            self.missing[prefix] = [n for k, n in names.items() if k not in values]
        return values

    def guard_frame(self, frame):
        if any(self.markers.matches(frame, name) for name in self.blocked):
            raise ValueError('遇到拦截画面，停止追寻')
        if sum(self.markers.matches(frame, n) for n in getattr(self.markers, 'landmarks', {})) > 1:
            raise ValueError('多个追寻地标同时匹配')

    def read(self, frame, *, at_start=False):
        self.guard_frame(frame)
        if not self.markers.matches(frame, self.hud):
            return None
        if at_start and not all(self.markers.matches(frame, n) for n in (self.start, *self.required)):
            return None
        data = [self.markers.read(frame, choices, numeric=True, pending=True)
                for choices in (self.total, *self.parts)]
        if None in data:
            return None
        return Progress(data[0], tuple(data[1:]))

    def scan(self, frame):
        self.guard_frame(frame)
        if not self.markers.matches(frame, self.hud):
            raise ValueError('未确认挑战界面')
        values = self.read(frame)
        if values is None:
            raise ValueError('总数或分段读数未知，需补充模板')
        index = values.next_section(self.capacities)
        return dict(area=self.area, at_start=self.markers.matches(frame, self.start),
                    total=values.total, parts=values.parts,
                    next_section=None if index is None else index + 1,
                    landmarks=[n for n in getattr(self.markers, 'landmarks', {})
                               if self.markers.matches(frame, n)])


class SectionRoute(SectionReader):
    """只在明确选择分段配置时启用。旧版逐组路线仍要求从零开始。"""

    def __init__(self, config, markers, info):
        spec = config['pursuit']
        if set(spec).intersection(('steps', 'graphs', 'cards', 'enter', 'switch_at')):
            raise ValueError('挑战内分段路线不能与追寻卡流程混用')
        super().__init__(spec, markers)
        markers = self.markers
        self.required = [spec['unlocked'][n] for n in info['nodes']]
        if info['abilities']:
            self.required.append(spec['equipped'][info['abilities'][0]])
        checks = [self.hud, self.start, self.finish, *self.required, *self.blocked]
        if any(n not in markers.regions for n in checks):
            raise ValueError('缺少挑战界面、起点、完成、拦截或能力标记')
        markers.require_independent(checks)
        for field in (self.total, *self.parts):
            for name in field:
                if any(markers.same_evidence(name, check) for check in checks):
                    raise ValueError(f'计数不能复用界面标记 {name}')
        self.guide = GroundGuide(spec['navigation']) if 'navigation' in spec else None
        self.non_landmarks = {self.hud, self.finish, *self.required, *self.blocked,
                              *self.total, *(n for field in self.parts for n in field)}
        self.routes = []
        for section in self.sections:
            steps = self._compile(section['steps'], config)
            back = self._compile(section['back'], config)
            if self.start not in steps[0]['before'] or self.start not in back[-1]['after']:
                raise ValueError('每个路段都要从固定起点出发并提供返回起点的动作')
            shared = set(steps[-1]['after']).intersection(back[0]['before'])
            if not shared.difference(self.non_landmarks, {self.start}):
                raise ValueError('去程终点与返回起点之间缺少共同地标')
            fallback = self._compile(section['recover'], config) if 'recover' in section else None
            if fallback and self.start not in fallback[-1]['after']:
                raise ValueError('恢复路线必须返回固定起点')
            if fallback and not set(fallback[0]['before']).difference(self.non_landmarks, {self.start}):
                raise ValueError('恢复路线需要独立的落点地标')
            self.routes.append((steps, back, fallback))

    def _compile(self, steps, config):
        if not isinstance(steps, list) or not steps:
            raise ValueError('每段需提供非空的去程、回程或恢复步骤')
        compiled = []
        for raw in steps:
            if 'checkpoint' in raw or 'before_blocked' in raw or 'after_blocked' in raw:
                raise ValueError('分段动作使用独立路段读数和 blocked')
            if raw['action'] == 'navigate':
                if not self.guide:
                    raise ValueError('坐标动作需要独立底图与 navigation 配置')
                self.guide.validate(raw['points'])
                # 与现有视觉步骤使用同样的前、后置地标检查。
                [item] = compile_steps([dict(raw, action='wait')], self.markers, {})
                item['action'] = 'navigate'
            else:
                [item] = compile_steps([raw], self.markers, config.get('bindings', {}))
            if item['action'] in ('glide', 'ability'):
                marker = config['pursuit']['equipped'][item['ability']]
                if marker not in item['before']:
                    raise ValueError('使用能力前需要核对已装备状态')
            compiled.append(item)
        return compiled

    def _run_steps(self, steps, watched, log):
        for step in steps:
            if step['action'] == 'navigate':
                _wait(step, self.markers, watched, '平地出发', before=True)
                watched.driving = step.get('blocked', ())
                try:
                    self.guide.walk(step['points'], watched, log)
                finally:
                    watched.driving = ()
                _wait(step, self.markers, watched, '平地到达', before=False)
            else:
                execute([step], self.markers, watched, log)

    def _confirm(self, first, device):
        # 最后一颗可以先于动作终点出现。满额必须持续两帧，完成凭据可随后出现。
        deadline = device.now() + 4
        frame = first
        full_frames = finish_frames = 0
        while device.now() < deadline:
            self.guard_frame(frame)
            total = self.markers.read(frame, self.total, numeric=True, pending=True)
            if total is not None and total != 40:
                raise ValueError('满额后总数发生冲突')
            if total == 40:
                if not any(self.markers.matches(frame, m) for m in (self.hud, self.finish)):
                    raise ValueError('满额画面缺少追寻界面或完成标记')
                if self.markers.matches(frame, self.hud):
                    for field, cap in zip(self.parts, self.capacities):
                        n = self.markers.read(frame, field, numeric=True, pending=True)
                        if n is not None and n != cap:
                            raise ValueError('满额后路段进度发生冲突')
                full_frames += 1
            elif full_frames < 2:
                raise ValueError('40/40 未连续确认')
            finish_frames = finish_frames + 1 if self.markers.matches(frame, self.finish) else 0
            if full_frames >= 2 and finish_frames >= 2:
                return
            device.pause()
            frame = device.frame()
        raise TimeoutError('已松键，未确认 40/40 和完成画面')

    def run(self, device, log, stable):
        watched = WatchedDevice(device, self)
        def progress(at_start):
            p, _ = stable(watched, lambda f: self.read(f, at_start=at_start),
                          '起点与路段读数' if at_start else '各路段读数')
            p.next_section(self.capacities)
            log(f'{self.area}  {p.total}/40  ' + '  '.join(
                f'{n}/{cap}' for n, cap in zip(p.parts, self.capacities)))
            return p

        # 不把启动时已经结束的挑战计入本次成功。
        def initial(frame):
            if self.markers.matches(frame, self.finish):
                raise ValueError('启动前已出现完成画面，未执行')
            return self.read(frame, at_start=True)

        current, _ = stable(device, initial, '挑战起点与分段进度')
        current.next_section(self.capacities)
        if current.total == 40:
            raise ValueError('启动前已满 40/40，未执行')
        stalled = 0
        try:
            while True:
                i = current.next_section(self.capacities)
                log(f'{self.area}  {current.total}/40  补跑路段 {i+1}  '
                    f'{current.parts[i]}/{self.capacities[i]}')
                steps, back, fallback = self.routes[i]
                try:
                    self._run_steps(steps, watched, log)
                except TimeoutError:
                    if not fallback:
                        raise
                    device.release()
                    log('去程超时，仅按已标定的恢复地标返回')
                    self._run_steps(fallback, watched, log)
                    observed = current
                else:
                    observed = progress(False)
                    observed.check_forward(current)
                    self._run_steps(back, watched, log)
                updated = progress(True)
                updated.check_forward(observed)
                stalled = stalled + 1 if updated == current else 0
                if stalled >= self.limit:
                    raise RuntimeError(f'路段 {i+1} 连续 {stalled} 次无进展，已停止')
                current = updated
        except _Full as signal:
            self._confirm(signal.args[0], device)
            log('已确认本次达到 40/40 和追寻完成画面')
