"""用前后错开一帧的小地图复查方向。结果只标注证据强弱，不添加动作。"""
import cv2

from tasks.pursuit_cave_motion import CaveMotion, continuous, yaw


def _units(clips):
    for clip in clips:
        if clip['action'] == 'climb':
            continue  # 绳段依据绳体和背景升降，不能用水平光流验证。
        start, end = round(clip['start']*10), round(clip['end']*10)
        if end <= start or (end-start) % 6:
            raise ValueError('方向复测需要完整的 0.6 秒窗口')
        for tick in range(start, end, 6):
            yield clip, tick


def _compare(units, views):
    support, windows = {}, []
    for clip, tick in units:
        key = clip['direction']
        votes = [views[d].movement(tick, tick+6)
                 if continuous(tick+d/3, tick+6+d/3) else None for d in (-1, 0, 1)]
        count = votes.count(key) if votes[1] == key and set(votes) <= {key, None} else 0
        press = str(clip['press_frame'])
        support[press] = min(support.get(press, 3), count)
        windows.append(dict(press_frame=clip['press_frame'], reference=tick*3, votes=votes))
    return dict(support=support, windows=windows)


def direction_report(video, clips):
    """只保留通过起止地标复测的片段所需小地图，不重复缓存整段视频。"""
    units = list(_units(clips))
    ticks = {i for _, t in units for i in range(t, t+7)}
    views = {d: CaveMotion() for d in (-1, 0, 1)}
    if ticks:
        cap = cv2.VideoCapture(str(video))
        try:
            for frame in range(max(ticks)*3+2):
                if not cap.grab():
                    raise ValueError(f'方向复测缺少第 {frame} 帧')
                tick, offset = divmod(frame+1, 3)
                if tick not in ticks:
                    continue
                ok, image = cap.retrieve()
                if not ok:
                    raise ValueError(f'方向复测无法读取第 {frame} 帧')
                view = views[offset-1]
                tile = view.maps[tick] = image[:110, 25:135].copy()
                view.angles[tick] = yaw(tile)
        finally:
            cap.release()
    return _compare(units, views)
