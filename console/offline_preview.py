"""生成可直接用浏览器打开的单文件演练页。只读内置底图和离线样本。"""
from __future__ import annotations

import base64
import hashlib
import json
import math
from pathlib import Path
import webbrowser

import cv2

from core.mapping import TerrainMap, TerrainType
from core.mapping.audit import inspect_map
from core.mapping.region import LEGACY_STAR_SEA_ORIGIN_PX, STAR_SEA
from core.planner import TerrainPathfinder
from tasks.pursuit_reviews import review_rows

ROOT = Path(__file__).resolve().parents[1]
STATIONS = ('无界枢纽', '主岛', '晶簇之谷', '繁星之滨', '海滩')
# 像素矩形，仅用于在同一组端点之间比较有、无障碍的 A* 结果。
OBSTACLE = (420, 310, 140, 120)


def _map_data(folder: Path) -> dict:
    region, stations, digest = inspect_map(folder)
    if (digest != STAR_SEA or region.image_size != (960, 495)
            or tuple(region.metadata['origin_px']) != LEGACY_STAR_SEA_ORIGIN_PX
            or region.metadata['scale_xy'] != [1, 1] or set(stations) != set(STATIONS)):
        raise ValueError('演练需要仓库内置的星海样图及五个站点，请检查 maps/star_sea')

    coords = [stations[name] for name in STATIONS]
    project = region.transform.world_to_pixel
    terrain = TerrainMap.create_passable_default(region, cell_size_world=10, default_terrain=TerrainType.ROAD)
    finder = TerrainPathfinder(terrain)
    plans = {}
    for blocked in (0, 1):
        if blocked:
            x, y, w, h = OBSTACLE
            terrain.set_rect_terrain(x // 10, y // 10, (x+w) // 10 - 1, (y+h) // 10 - 1,
                                     TerrainType.CLIFF_IMPASSABLE)
        for i, start in enumerate(coords):
            for j, goal in enumerate(coords):
                if i == j:
                    continue
                result = finder.plan_walk_path(start, goal)
                if not result.reachable or not all(
                    terrain.is_line_of_sight_clear(a, b)
                    for a, b in zip(result.waypoints, result.waypoints[1:])
                ):
                    raise ValueError(f'示例路线不可达：{STATIONS[i]} → {STATIONS[j]}')
                plans[f'{i}-{j}-{blocked}'] = [project(point) for point in result.waypoints]

    return {
        'image': base64.b64encode((folder / '_map-frame.png').read_bytes()).decode('ascii'),
        'stations': [{'name': name, 'point': project(stations[name])} for name in STATIONS],
        'obstacle': OBSTACLE, 'plans': plans,
    }


def _valid_number(value) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def _recording(name: str, replay: dict, cues=None, review=None) -> dict:
    """每段独立定位。只保留回放需要的数值和读数，去掉源链接。"""
    hz, start, tracks = replay['hz'], replay['start'], replay['tracks']
    if (not _valid_number(hz) or hz <= 0 or not _valid_number(start) or start < 0
            or not isinstance(tracks, list) or not tracks):
        raise ValueError(f'{name} 采样设置无效')
    boundary = 0
    for track in tracks:
        if (not isinstance(track, list) or len(track) < 3 or len(track) % 2 == 0
                or type(track[0]) is not int or track[0] < boundary
                or not all(_valid_number(n) for n in track[1:])):
            raise ValueError(f'{name} 轨迹缺失、重叠或坐标无效')
        boundary = track[0] + (len(track) - 1) // 2

    groups = []
    count, previous = 0, start
    for group in replay['groups']:
        first, last, when, scene = (group[k] for k in ('first', 'last', 'observed', 'scene'))
        if (type(first) is not int or type(last) is not int or first != count + 1
                or not first <= last <= 40 or not _valid_number(when) or when <= previous
                or not isinstance(scene, str)):
            raise ValueError(f'{name} 组末读数或时间无效')
        groups.append({'time': when, 'count': last, 'scene': scene})
        count, previous = last, when
    if not groups:
        raise ValueError(f'{name} 缺少组末读数')
    zero = None
    if 'confirmed_frames' in replay:
        # 保留 observed 原始模板时间，导出的播放时间使用两路均确认的那一帧。
        frames, fps = replay['confirmed_frames'], replay.get('fps')
        keys = ['0', *(str(group['count']) for group in groups)]
        if (not isinstance(frames, dict) or frames.keys() != set(keys)
                or not _valid_number(fps) or fps <= 0
                or any(type(frame) is not int or frame < 0 for frame in frames.values())):
            raise ValueError(f'{name} 确认帧或帧率无效')
        times = [frames[key]/fps for key in keys]
        if (times[0] < start or not all(map(math.isfinite, times))
                or any(a >= b for a, b in zip(times, times[1:]))):
            raise ValueError(f'{name} 确认帧顺序无效')
        zero = times[0]
        for group, when in zip(groups, times[1:]):
            group['time'] = when
    events = []
    if cues is not None:
        part = cues['part']
        if (type(part) is not int or replay['url'] != f'https://www.bilibili.com/video/BV1mBDYBAELq/?p={part}'
                or not isinstance(cues['events'], list)):
            raise ValueError(f'{name} 动作线索与参考片不一致')
        previous = 0
        for kind, begin, end in cues['events']:
            if (kind not in ('jump', 'rise', 'glide') or not _valid_number(begin) or not _valid_number(end)
                    or not previous <= begin <= end <= groups[-1]['time']):
                raise ValueError(f'{name} 动作类型或时间无效')
            previous = begin
            events.append([kind, begin, end])
    reviews = review_rows(name, replay, cues, review) if review is not None else []
    return {'name': name, 'start': start, 'hz': hz, 'tracks': tracks, 'groups': groups,
            'events': events, 'reviews': reviews, 'zeroTime': zero}


def _trace_sample(path: Path) -> list[dict]:
    # 只打包界面需要的七个字段。屏蔽样本中额外的路径、配置或其他元数据。
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError('模拟记录超过 4 MiB')
    rows = []
    previous = -1
    fields = ('clock', 'ts', 'region_id', 'x', 'y', 'state', 'collections_succeeded')
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        raw = json.loads(line)
        row = {key: raw.get(key) for key in fields} if isinstance(raw, dict) else {}
        if (row.get('clock') != 'simulation'
                or not all(_valid_number(row[k]) and abs(row[k]) < 1e8 for k in ('ts', 'x', 'y'))
                or row['ts'] < 0 or row['ts'] <= previous
                or type(row['collections_succeeded']) is not int or not 0 <= row['collections_succeeded'] < 2**53
                or not isinstance(row['region_id'], str) or not row['region_id'].strip() or len(row['region_id']) > 100
                or not isinstance(row['state'], str) or len(row['state']) > 80
                or (rows and rows[0]['region_id'] != row['region_id'])):
            raise ValueError(f'第 {len(rows) + 1} 条模拟采样无效')
        rows.append(row)
        previous = row['ts']
    if not 2 <= len(rows) <= 20000:
        raise ValueError('模拟记录需要 2 至 20,000 条采样')
    return rows


def build_preview(root: Path = ROOT) -> str:
    try:
        model = _map_data(root / 'maps' / 'star_sea')
        raw = json.loads((root / 'routes' / 'pursuit.json').read_text(encoding='utf-8'))
        cues = json.loads((root / 'routes' / 'pursuit_cues.json').read_text(encoding='utf-8'))
        reviews = json.loads((root / 'routes' / 'pursuit_cue_reviews.json').read_text(encoding='utf-8'))
        if not isinstance(cues, dict) or cues.keys() != raw['routes'].keys():
            raise ValueError('动作线索与追寻分区不一致')
        if (not isinstance(reviews, dict) or reviews.keys() != cues.keys()
                or any(not isinstance(v, dict) for v in reviews.values())):
            raise ValueError('复核表与追寻分区不一致')
        model['areas'] = [_recording(k, v['replay'], cues[k], reviews[k]) for k, v in raw['routes'].items()]
        if not model['areas']:
            raise ValueError('缺少分区回放')
        model['trace'] = _trace_sample(root / 'examples' / 'offline_trace.jsonl')
        data = json.dumps(model, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError, cv2.error) as exc:
        raise ValueError(f'离线样本格式无效：{exc}') from exc
    template = (root / 'console' / 'offline_preview.html').read_text(encoding='utf-8')
    if template.count('<!--OFFLINE_DATA-->') != 1:
        raise ValueError('离线页面模板缺少唯一的数据标记')
    return template.replace('<!--OFFLINE_DATA-->', data.replace('<', r'\u003c'))


def export_preview(output: Path | None = None) -> Path:
    """桌面入口按内容复用缓存。命令行明确指定路径时禁止覆盖已有文件。"""
    html = build_preview().encode('utf-8')
    if output is None:
        key = hashlib.sha256(html).hexdigest()[:16]
        output = ROOT / 'cache' / f'offline-{key}.html'
        if output.is_file() and output.read_bytes() == html:
            return output
    if output.suffix.lower() != '.html':
        raise ValueError('离线预览需要新的 .html 文件名')
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('xb') as file:
        file.write(html)
    return output.resolve()


def open_preview() -> str:
    output = export_preview()
    try:
        if webbrowser.open(output.as_uri()):
            return f'离线预览已生成 · {output}'
    except (OSError, webbrowser.Error):
        pass
    return f'请在本机浏览器中打开 {output}'
