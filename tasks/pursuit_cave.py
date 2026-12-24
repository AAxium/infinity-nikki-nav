"""心愿洞窟只读跟跑。按总数与三段读数提示下一组，绝不据此推算位置或发送输入。"""
from pathlib import Path
import time

import cv2
import numpy as np

from core.reference_frame import check_client
from tasks.pursuit import KNOWLEDGE
from tasks.pursuit_replay import CounterReader, Milestones, counter_detail, counter_patch


AREA = '心愿洞窟'
ROUTE = KNOWLEDGE['routes'][AREA]
REPLAY = ROUTE['replay']
GROUPS = REPLAY['groups']
COUNTS = (0, *(g['last'] for g in GROUPS))
TEMPLATES = Path('cache/pursuit-local/cave-p3.npz')
# 只在双帧计数通过后提示下一组。原片手柄图标不能代表本机能力已装备。
HINTS = {
    3: '跳上左侧粉色蘑菇旁的石沿，向右再跳，漂浮收前三颗',
    6: '变小穿树洞，出洞左转，恢复原身后沿岩壁跳跃收集',
    10: '变小穿左侧小洞后恢复。每根绳都先变小，避刺爬到顶再恢复，最后向左收集',
    14: '变小穿过树根缺口后恢复。过灯笼锚点，借网弹起，漂浮到小船上',
    17: '在船头等船靠近石台再起跳，漂浮经过荷叶收集',
    21: '上岸左转，变小穿第一处矮洞。到大树前左转穿第二处矮洞，在花丛恢复原身',
    24: '变小原路折返，出洞见大树后左转并恢复原身，到断岩边再起跳漂浮到对面',
    27: '在小水潭前起跳，漂浮穿过水面上方三颗，核对第二段 17/17',
    30: '落到对岸后变小爬第三根绳，过锚点恢复。站稳粉云，等它升近第一张织梦网再跳过去收三颗',
    34: '借第二张织梦网弹起，漂浮到炮台后变小。先调查，看到发射提示后再发射，等计数重现',
    37: '发射后借下方织梦网弹起，沿石壁收三颗，确认累计 37/40',
    40: '落地后恢复原身，跳过荷叶登上高岩，沿瀑布去金色光圈',
}


def anchors():
    fps = REPLAY['fps']
    return [round(t * fps) for t in (REPLAY['start'], *(g['observed'] for g in GROUPS))]


def panel_patch(frame):
    # 左侧三行分段数字，包含各自分母。留出客户端与攻略布局的位移余量。
    return cv2.resize(frame, (852, 480), interpolation=cv2.INTER_AREA)[145:218, 78:164].copy()


class CaveProgress:
    def __init__(self, counters, panels):
        if (counters.shape != (len(COUNTS), 45, 80, 3) or panels.shape != (len(COUNTS), 73, 86, 3)
                or counters.dtype != np.uint8 or panels.dtype != np.uint8):
            raise ValueError('心愿洞窟标定图尺寸或类型错误')
        self.reader = CounterReader(dict(zip(COUNTS, counters)))
        self.panels = {n: counter_detail(p)[18:52, 27:58] for n, p in zip(COUNTS, panels)}
        for n, counter in zip(COUNTS, counters):
            if self.reader.classify(counter) != n or self.panels[n].std() < 5:
                raise ValueError(f'心愿洞窟 {n} 颗参考画面不清晰或计数冲突')
        self.milestones = Milestones(GROUPS)
        self.last = None

    @classmethod
    def load(cls, path=TEMPLATES):
        if not path.is_file():
            raise ValueError('缺少心愿洞窟模板，请先用 tools/replay_cave.py 核对 P3 原片')
        with np.load(path, allow_pickle=False) as refs:
            if not np.array_equal(refs['frames'], anchors()):
                raise ValueError('心愿洞窟路线已更新，请重新核对原片')
            return cls(refs['counters'], refs['panels'])

    def observe(self, counter, panel, timestamp):
        # 30 fps 下恰好相隔 12 帧时，浮点相减可能得到 0.4000000000000057。
        if self.last is not None and (timestamp <= self.last or timestamp - self.last > .4 + 1e-9):
            self.reader.previous = None
        if self.last is not None and timestamp <= self.last:
            return None
        self.last = timestamp
        expected = self.milestones.expected
        if expected is None:
            return None
        count = self.reader.read(counter)
        if self.reader.previous != expected:
            return None
        detail = counter_detail(panel)
        scores = {n: cv2.matchTemplate(detail, ref, cv2.TM_CCOEFF_NORMED).max()
                  for n, ref in self.panels.items()}
        score = scores.pop(expected)
        # 不同组只有一行数字改变时，错误分段模板也可能超过 .90。
        if score < .80 or score - max(scores.values()) < .012:
            self.reader.previous = None
            return None
        if not self.milestones.update(count):
            return None
        if self.milestones.expected is None:
            return '心愿洞窟 40/40，三段读数已核对。请在游戏内确认终点。'
        target = next(g for g in GROUPS if g['last'] == self.milestones.expected)
        return (f"心愿洞窟 {expected}/40 · 下一组 {target['first']}–{target['last']} · {target['scene']}\n"
                + HINTS[target['last']])


def follow(progress, capture, guard, stop, log):
    """只使用前台采集器。此路径不创建 Live 或输入设备，不保存截图。"""
    identity = None
    started = time.monotonic()
    log('心愿洞窟只读跟跑，请从调查 0/40 开始。按 F12 或 End 停止。')
    while time.monotonic() - started < 600:
        if stop.is_set() or guard.is_stopped or guard.poll_once() is True:
            raise RuntimeError('已停止')
        sample_start = time.monotonic()
        window = capture.locator.locate(require_visible=True, allow_minimized=False)
        current = window.hwnd, window.pid, window.client_rect
        if not window.is_foreground or (identity is not None and identity != current):
            raise RuntimeError('游戏窗口变化或失焦')
        identity = current
        packet = capture.capture(window_info=window)
        if not packet.is_foreground or packet.client_rect != window.client_rect:
            raise RuntimeError('截屏窗口变化或失焦')
        check_client(packet.raw_size)
        frame = packet.norm_bgr
        message = progress.observe(counter_patch(frame), panel_patch(frame), packet.timestamp_monotonic)
        if message:
            log(message)
            if progress.milestones.expected is None:
                return
        if progress.milestones.confirmed is None and time.monotonic() - started > 20:
            raise TimeoutError('未识别洞窟起点的零颗和三段读数，已停止')
        # 最后三颗的满数画面短。将截屏和识别耗时算入 100 ms 周期，不等待首个 40 才加速。
        delay = .08
        if progress.milestones.expected == 40:
            delay = min(delay, max(.01, .10 - (time.monotonic() - sample_start)))
        stop.wait(delay)
    raise TimeoutError('只读跟跑达到十分钟上限')
