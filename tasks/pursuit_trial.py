"""挑战内的短段试跑。只从本机标定图读取像素，动作和时限由程序限定。"""

from dataclasses import dataclass
import json
from pathlib import Path
import time

import cv2

from core.reference_frame import load_reference
from tasks.pursuit_camera import RidgeControl


@dataclass(frozen=True)
class Node:
    label: str
    landmark: tuple[int, int, int, int]
    count: int = 0
    terrain: tuple[int, int, int, int] | None = None


@dataclass(frozen=True)
class Leg:
    target: str
    direction: str
    max_hold: float
    action: str = 'move'


# 只使用地形、小地图、任务文字和计数。坡口到木栏侧缺少可信转向回执。
NODES = {
    'village': {
        'start': Node('蒂多尼村起点', (208, 170, 130, 67)),
        'slope': Node('上坡路口', (563, 130, 176, 117)),
        'side': Node('木栏左侧入镜', (25, 220, 95, 98)),
        'fence': Node('木栏旁', (240, 202, 155, 128)),
        'lamp': Node('路灯旁', (124, 129, 113, 151)),
    },
    'valley': {
        'takeoff': Node('落石谷起跳点', (353, 101, 89, 60)),
        'net': Node('织梦网前的矮石', (376, 46, 179, 78)),
        'platform': Node('落石谷高台', (461, 117, 75, 42), 1),
        'three': Node('第一组三颗', (84, 180, 54, 13), 3),
    },
    # 同为三颗时，尚未转向的高台与已对准灰石的画面不同。不能直接接续。
    'valley-ridge': {
        'aligned': Node('已对准灰石上的三颗结晶', (526, 60, 123, 40), 3, (519, 150, 162, 64)),
        'six': Node('岩台六颗', (84, 180, 54, 13), 6),
    },
}
LEGS = {
    'start': Leg('slope', 'W', 1.45),
    'side': Leg('fence', 'A', .60),
    'fence': Leg('lamp', 'W', 1.55),
    'takeoff': Leg('net', 'W', 1.2, 'jump'),
    'platform': Leg('three', 'W', 1.2),
    'aligned': Leg('six', 'W', 1.2, 'jump'),
}
OBJECTIVE = (77, 141, 130, 29)
TOTAL = (490, 104, 20, 14)
DIGIT = (478, 104, 10, 14)
FIRST_DIGIT = (121, 182, 8, 10)
MAP = (59, 23, 67, 62)
INVITE = (327, 253, 66, 18)
LOCAL = Path('cache/pursuit-local')
RUNS = Path('cache/pursuit-runs')


def _similar(frame, ref, box, margin=0):
    x, y, w, h = box
    patch = ref[y:y+h, x:x+w]
    actual = frame[y-margin:y+h+margin, x-margin:x+w+margin]
    return cv2.matchTemplate(actual, patch, cv2.TM_CCOEFF_NORMED).max()


def regions(name):
    if name == 'invite':
        return (INVITE,)
    node = next(nodes[name] for nodes in NODES.values() if name in nodes)
    boxes = (OBJECTIVE, TOTAL, DIGIT, MAP, node.landmark)
    if name in NODES['valley-ridge']:
        boxes += (FIRST_DIGIT,)
    return boxes + ((node.terrain,) if node.terrain else ())


class TrialViews:
    def __init__(self, refs):
        self.refs = refs
        self.nodes = {name: node for area in NODES.values() for name, node in area.items()
                      if name in refs}
        if not self.nodes:
            raise ValueError('缺少本地试跑标定图，请先用 calibrate_trial 导入实拍画面')
        # 空白模板在 TM_CCOEFF_NORMED 中可能产生满分。拒绝损坏或缺失的素材。
        for area, nodes in NODES.items():
            required = set(nodes)
            if area == 'valley':
                required.add('invite')
            if required.intersection(refs) and not required.issubset(refs):
                raise ValueError(f'{area} 试跑标定图不完整')
        if 'aligned' in refs:
            if 'three' not in refs or _similar(refs['aligned'], refs['three'], DIGIT) < .89:
                raise ValueError('灰石试跑需要同一分区已确认的三颗模板')
            if _similar(refs['aligned'], refs['six'], DIGIT) >= .89:
                raise ValueError('灰石试跑的三颗、六颗模板无法区分')
        for name, frame in refs.items():
            for x, y, w, h in regions(name):
                if frame[y:y+h, x:x+w].std(axis=(0, 1)).max() < 10:
                    raise ValueError(f'{name} 标定区域缺少细节')
        self.hud = refs[next(iter(self.nodes))]
        for name, node in self.nodes.items():
            frame = refs[name]
            self.check(frame)
            if self.identify(frame) != name:
                raise ValueError(f'无法唯一确认标定画面：{node.label}')
            if (_similar(frame, self.hud, DIGIT) >= .89) != (node.count == 0):
                raise ValueError(f'标定计数冲突：{node.label}')

    @classmethod
    def load(cls, root=LOCAL):
        refs = {}
        for area, nodes in NODES.items():
            folder = root / area
            if folder.is_dir():
                names = list(nodes) + (['invite'] if area == 'valley' else [])
                for name in names:
                    refs[name] = load_reference(folder / f'{name}.png')
        return cls(refs)

    def active(self, frame):
        return (_similar(frame, self.hud, OBJECTIVE) >= .85
                and _similar(frame, self.hud, TOTAL) >= .86)

    def check(self, frame):
        if not self.active(frame):
            raise ValueError('未确认追寻任务栏与总数')
        if 'invite' in self.refs and _similar(frame, self.refs['invite'], INVITE) >= .93:
            raise ValueError('遇到联机邀请')

    def identify(self, frame):
        hits = []
        for name, node in self.nodes.items():
            ref = self.refs[name]
            if (_similar(frame, ref, DIGIT) >= .89
                    and _similar(frame, ref, MAP) >= .85
                    and (name not in NODES['valley-ridge'] or _similar(frame, ref, FIRST_DIGIT) >= .90)
                    and (not node.terrain or _similar(frame, ref, node.terrain, 8) >= .78)
                    and _similar(frame, ref, node.landmark, 8) >= .78):
                hits.append(name)
        if len(hits) > 1:
            raise ValueError('多个地标同时匹配')
        return hits[0] if hits else None


class Trial:
    """同一次连接内执行已确认的相邻短段。松键后才验收或写盘。"""

    def __init__(self, views, device, log):
        self.views = views
        self.device = device
        self.log = log
        self.events = []
        self.samples = {}
        self.started = device.now()

    def note(self, message):
        self.events.append({'seconds': round(self.device.now() - self.started, 3), 'message': message})
        self.log(message)

    def observe(self, phase, source=None):
        frame = self.device.frame()
        self.views.check(frame)
        self.samples[phase] = frame.copy()
        if source:
            if self.views.nodes[source].count == 0:
                if _similar(frame, self.views.refs[source], DIGIT) < .89:
                    raise ValueError('零颗计数已变化或看不清')
            elif _similar(frame, self.views.hud, DIGIT) >= .89:
                raise ValueError('计数意外归零')
        return self.views.identify(frame)

    def travel(self, source, leg):
        device = self.device
        goal = self.views.nodes[leg.target].label
        self.note(f'{leg.direction}{" + 空格" if leg.action == "jump" else ""} → {goal}')
        deadline = device.now() + leg.max_hold
        try:
            device.send({'action': leg.action, 'direction': leg.direction})
            while device.now() < deadline:
                device.pause()
                if device.now() >= deadline:
                    break
                seen = self.observe('motion', source)
                if seen == leg.target:
                    break
                if seen and seen != source:
                    raise ValueError('偏离标定路线')
                if self.views.nodes[source].count != self.views.nodes[leg.target].count:
                    # 计数先到而镜头仍在移动，先松键再核对分段读数。
                    if _similar(self.samples['motion'], self.views.refs[leg.target], DIGIT) >= .89:
                        break
        finally:
            device.release()

        # 提前看到目标就松键。允许惯性和相机跟随收敛，绝不靠补按猜测位置。
        self.note('已松键，核对' + goal)
        deadline = device.now() + 1.2
        previous = None
        while device.now() < deadline:
            device.pause()
            seen = self.observe('settled', source)
            if seen == previous == leg.target and device.now() <= deadline:
                self.note(f'已确认 {goal}')
                return
            previous = seen
        raise TimeoutError(f'未确认{goal}，已松键')

    def run_ridge(self, name):
        if name not in ('platform', 'three', 'aligned', 'six'):
            raise ValueError('落石谷连跑需要高台一颗、三颗或已对准灰石的起点')
        if name == 'six':
            return '已在岩台六颗，停止连跑'
        refs = self.views.refs
        if 'aligned' not in refs:
            raise ValueError('落石谷连跑需要灰石标定图')
        controller = RidgeControl(refs['three'], refs['aligned'])
        if name == 'platform':
            self.travel('platform', LEGS['platform'])
            name = 'three'

        def observe():
            seen = self.observe('motion', 'three')
            frame = self.samples['motion']
            if seen not in (None, 'three', 'aligned'):
                raise ValueError('高台位置异常')
            if not any(_similar(frame, refs[key], DIGIT) >= .89
                       and _similar(frame, refs[key], FIRST_DIGIT) >= .90
                       for key in ('three', 'aligned')):
                raise ValueError('高台三颗计数不一致')
            return controller.read(frame, seen == 'aligned')

        if name == 'three':
            controller.align(self.device, observe, self.note)
        else:
            for _ in range(2):
                self.device.pause()
                pose = observe()
                if (not pose.aligned or abs(pose.angle - controller.target) > 5
                        or abs(controller.check_path(pose)) > 1):
                    raise ValueError('起跳朝向或位置不稳定')
        self.samples = {'start': self.samples['motion']}
        self.travel('aligned', LEGS['aligned'])
        return '落石谷连跑已确认岩台六颗，停止'

    def run(self, *, ridge=False):
        first = self.observe('start')
        if first is None:
            raise ValueError('未匹配试跑起点，请核对位置、朝向和计数')
        self.device.pause()
        if self.observe('start') != first:
            raise ValueError('两帧位置不一致')
        name = first
        self.note('定位到' + self.views.nodes[name].label)
        if ridge:
            return self.run_ridge(name)
        while name in LEGS:
            leg = LEGS[name]
            if 'settled' in self.samples:
                self.samples = {'start': self.samples['settled']}
            self.travel(name, leg)
            name = leg.target
        label = self.views.nodes[name].label
        return f'已在{label}，无后续标定动作' if first == name else f'试跑结束于{label}，仅验证该短段'

    def save(self, root, stopped):
        folder = root / str(time.time_ns())
        folder.mkdir(parents=True)
        report = {'stopped': stopped, 'events': self.events}
        (folder / 'run.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
        if stopped:
            for phase, frame in self.samples.items():
                # 只保留通过追寻界面核验的画面，去掉底部 UID 与聊天栏。
                ok, data = cv2.imencode('.png', frame[:475])
                if ok:
                    (folder / f'{phase}.png').write_bytes(data.tobytes())


def run_trial(views, device, log, root=RUNS, *, ridge=False):
    trial = Trial(views, device, log)
    stopped = True
    try:
        try:
            result = trial.run(ridge=ridge)
        finally:
            device.release()
        trial.note(result)
        stopped = False
    except Exception as exc:
        trial.note(f'试跑停止  {exc}')
        raise
    finally:
        try:
            trial.save(root, stopped)
        except (OSError, cv2.error):
            log('试跑记录保存失败')
    return result
