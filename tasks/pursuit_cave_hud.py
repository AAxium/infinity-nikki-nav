"""仅支持心愿洞窟 P3 手柄界面。用 HUD 图标及独立的场景证据复核特殊动作。"""
import cv2
import numpy as np

from tasks.pursuit_inference import background_shift


# 帧号均从 0 开始。参考图仅从本机视频截取，不随报告输出。
FIRST = 360
NORMAL, SMALL, CAT, CAT_LIT, FLOAT, AIR = 1545, 4350, 1770, 1950, 3330, 3480
FORM_REFS = (SMALL, CAT, CAT_LIT, FLOAT, AIR, NORMAL)
PROMPT, FIRE = 6930, 6990
ROPE_WINDOWS = ((1550, 1760), (1910, 2150), (5910, 6050))
_Y, _X = np.mgrid[:73, :119]
_RADIUS = np.hypot(_X-94.7, _Y-46.5)
_INSIDE = (_RADIUS >= 13) & (_RADIUS < 17)
_OUTSIDE = (_RADIUS >= 19) & (_RADIUS < 21)


def _scores(images, refs):
    values = images.reshape(len(images), -1).astype(np.float32)
    values -= values.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if np.any(norms[refs] < 12 * np.sqrt(values.shape[1])):
        raise ValueError('P3 能力图标参考帧不清晰')
    values /= np.maximum(1, norms)
    return values @ values[refs].T


def _forms(hud, refs):
    rb = _scores(hud[:, 37:55, 12:31], [refs[-1], refs[0]])
    # 变小后 A 键有上行、圆形和亮起的圆形图案，字幕和技能光效会短暂遮挡。
    a = _scores(hud[:, 36:57, 83:106], refs)
    small = (rb[:, 1] > .85) & (rb[:, 1]-rb[:, 0] > .14) & (a[:, :3].max(axis=1) > .62)
    normal = (rb[:, 0] > .83) & (rb[:, 0]-rb[:, 1] > .14)
    return normal, small, a


def read_forms(references, observations):
    """参考图与观察帧分开，支持任意时刻开始的手柄 HUD。图标模糊时保留空值。"""
    n = len(FORM_REFS)
    if (references.shape != (n, 73, 119) or observations.shape[1:] != (73, 119)
            or references.dtype != np.uint8 or observations.dtype != np.uint8):
        raise ValueError('P3 形态图标尺寸或类型错误')
    normal, small, _ = _forms(np.concatenate((references, observations)), list(range(n)))
    return ['normal' if a else 'small' if b else None for a, b in zip(normal[n:], small[n:])]


def icon_states(hud):
    """同时检查 RB 图案与 A 键图案。漂浮可用时未必已开启，另验外圈相对亮度。"""
    normal, small, a = _forms(hud, [i-FIRST for i in FORM_REFS])
    available = normal & (a[:, 3:5].max(axis=1) > .82)
    # P3 普通形态起跳后 RB 变暗，A 图标右侧的箭头先点亮，再换成空中图标。
    white = np.percentile(hud[:, 37:55, 12:31], 92, axis=(1, 2))
    arrow = np.percentile(hud[:, 40:55, 100:108], 80, axis=(1, 2))
    ring = hud[:, _INSIDE].mean(axis=1)
    glow = ring - hud[:, _OUTSIDE].mean(axis=1)
    return dict(small=small, normal=normal, floating=available & (ring > 101) & (glow > 21),
                airborne=available & (glow < 12),
                jump_ready=normal & (white > 190) & (a[:, 5] > .80) & (arrow < 175),
                dim=white < 170, jump_arrow=(arrow > 205) & (a[:, 5] > .53),
                air_icon=available, stable_air=available & np.r_[False, available[:-1]])


def spans(mask, *, first=FIRST, minimum=6, join=0):
    """每段要求连续证据，至少跨过两组 3 帧。起止用闭开区间。"""
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)
    result = []
    for a, b in edges:
        if b-a < minimum:
            continue
        start, end = first + int(a), first + int(b)
        if result and start - result[-1][1] <= join:
            start = result.pop()[0]
        result.append((start, end))
    return result


def jump_events(states):
    """只记录普通形态的起跳线索。按顺序核对一秒内的 HUD，不从离地猜方向。"""
    ready, dim = states['jump_ready'], states['dim']
    events = []
    for index in np.flatnonzero(ready[:-1] & dim[1:]) + 1:
        j = int(index)
        if j < 5 or j + 31 > len(ready) or not ready[j-4:j].all():
            continue
        if dim[j:j+12].sum() < 8 or states['normal'][j:j+12].sum() < 9:
            continue
        arrows = spans(states['jump_arrow'][j:j+13], first=j, minimum=3)
        air = spans(states['air_icon'][j:j+31], first=j, minimum=3)
        if not arrows or not air or air[0][0] < max(j+12, arrows[0][1]):
            continue
        start = FIRST+j
        if events and start <= events[-1]['confirmed']:
            continue
        after = FIRST+air[0][0]
        events.append(dict(action='jump', before=start-1, signal=start,
                           arrow=FIRST+arrows[0][0], after=after, confirmed=after+2))
    return events


def transitions(states):
    changes = []
    forms = sorted((a, b, key) for key in ('normal', 'small') for a, b in spans(states[key]))
    for (_, stop, before), (start, _, after) in zip(forms, forms[1:]):
        # 变身动画和光效会遮挡图标。保留切换区间，不能从中定位实际按键帧。
        if before != after and 0 <= start-stop <= 36:
            changes.append(dict(action='shrink' if after == 'small' else 'restore',
                                before=stop-1, after=start, confirmed=start+5))
    # 只有从空中待用变成外圈点亮才提出漂浮操作。首次看到就点亮的只记录状态。
    airborne = spans(states['airborne'])
    floating = spans(states['floating'], join=4)
    for a, b in floating:
        prior = next((stop for _, stop in reversed(airborne) if stop <= a), None)
        if prior and a-prior <= 12:
            changes.append(dict(action='glide', before=prior-1, after=a, confirmed=a+5))
    return sorted(changes, key=lambda e: e['after']), floating


def rope_visible(roi):
    # 黄色绳体需要形成连续竖带。偏到画面外侧、绳顶或只见黄色光点时不做判断。
    mask = cv2.inRange(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV), (12, 65, 75), (42, 255, 255))
    density = np.convolve((mask > 0).mean(axis=0), np.ones(6)/6, mode='valid')
    return bool(density[45:160].max() >= .72)


def climbing(rope, small):
    """黄色绳、变小图标、背景向下同时成立，才把一小段上攀列为 W 候选。"""
    clips = []
    for num, (lo, hi) in enumerate(ROPE_WINDOWS, 1):
        times = [i for i in sorted(rope) if lo <= i <= hi and rope[i] and small[i-FIRST-3:i-FIRST+1].all()]
        for seq in np.split(times, np.flatnonzero(np.diff(times) != 3)+1):
            if len(seq) >= 4 and sum(rope[i] for i in seq) >= 18:
                clips.append(dict(rope=num, start=int(seq[0])-3, end=int(seq[-1])))
    return clips


def cannon_chain(prompt, fire, small, changes, readings):
    """调查、炮台操作栏、发射后重新读到 34 颗缺一不可。不能把炮台退出键当成调查。"""
    selected = [e for e in changes if e['action'] == 'shrink' and e['after'] >= readings[30]]
    if not selected:
        return []
    enter = selected[0]['confirmed']
    for a, b in spans(prompt, first=228*30):
        # “调查”可在变小动画结束前出现。两者须重叠六帧，且交互发生在变小已确认后。
        start = max(a, selected[0]['after'])
        if b <= enter or start-enter > 18 or start+6 > b or not small[start-FIRST:start-FIRST+6].all():
            continue
        for c, d in spans(fire, first=228*30, minimum=15):
            if 0 <= c-b <= 18 and 0 < readings[34]-d <= 75:
                return [dict(action='investigate', before=b-1, after=c, confirmed=c+14),
                        dict(action='fire', before=d-1, after=readings[34], confirmed=readings[34])]
    return []


class CaveHUD:
    def __init__(self):
        self.icons, self.prompt, self.fire = [], [], []
        self.rope = {}
        self.previous = None

    def read(self, index, frame):
        if index != FIRST + len(self.icons):
            raise ValueError('P3 特殊动作采样缺帧')
        self.icons.append(frame[394:467, 690:809, 1].copy())
        if 228*30 <= index <= 237*30:
            self.prompt.append(frame[246:332, 430:580, 1].copy())
            self.fire.append(frame[450:, 621:, 1].copy())
        if index % 3 or not any(a-3 <= index <= b for a, b in ROPE_WINDOWS):
            return
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        reduced = cv2.resize(gray, (426, 240), interpolation=cv2.INTER_AREA)
        visible = rope_visible(frame[108:376, 320:530])
        if visible and self.previous and self.previous[0] == index-3 and self.previous[2]:
            delta = background_shift(self.previous[1], reduced)
            if delta and 3 < delta[1] < 42 and abs(delta[0]) < .8*delta[1]:
                self.rope[index] = delta[1]
        self.previous = index, reduced, visible

    def report(self, verified):
        states = icon_states(np.stack(self.icons))
        changes, floating = transitions(states)
        p = self.prompt[PROMPT-228*30][26:47, 25:69]
        f = self.fire[FIRE-228*30][:17, 91:201]
        if min(p.std(), f.std()) < 12:
            raise ValueError('P3 炮台提示参考图不清晰')
        def matches(rows, ref, threshold):
            return np.array([cv2.matchTemplate(row, ref, cv2.TM_CCOEFF_NORMED).max() >= threshold
                             for row in rows])
        counts = {r['count']: r['frame'] for r in verified}
        prompt = matches(self.prompt, p, .84)
        fire = matches(self.fire, f, .93)
        cannon = cannon_chain(prompt, fire, states['small'], changes, counts)
        for name, flags in (('prompt', prompt), ('fire', fire)):
            states[name] = np.zeros_like(states['normal'])
            offset = 228*30-FIRST
            states[name][offset:offset+len(flags)] = flags
        self.states = states
        return dict(changes=changes, floating=floating, climbs=climbing(self.rope, states['small']),
                    cannon=cannon, jumps=jump_events(states))
