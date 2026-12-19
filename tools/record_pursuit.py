"""手动跟跑只读录制与离线路点提取。不会创建输入设备，也不读取玩家按键。"""
import argparse
import json
import math
from pathlib import Path
import sys
import time

import cv2

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.reference_frame import check_client, load_reference
from tasks.pursuit import ROUTES, read_timing
from tasks.pursuit_navigation import RouteVision, distance_to_leg, number


def simplify(points, tolerance):
    """迭代保留折线中偏离首尾线段最远的点。返回的是原始采样索引。"""
    if len(points) < 2:
        return list(range(len(points)))
    needed = {0, len(points)-1}
    pending = [(0, len(points)-1)]
    while pending:
        lo, hi = pending.pop()
        if hi <= lo+1:
            continue
        error, k = max((distance_to_leg(points[i], points[lo], points[hi]), i)
                       for i in range(lo+1, hi))
        if error > tolerance:
            needed.add(k)
            pending.extend(((lo, k), (k, hi)))
    return sorted(needed)


def build_draft(samples, *, tolerance=1., pins=(), cuts=()):
    """不跨越丢定位、长时间缺帧、异常位移或人工断点。"""
    number(tolerance, .01, 10, '简化误差')
    if any(type(i) is not int or not 0 <= i < len(samples) for i in (*pins, *cuts)):
        raise ValueError('保留点或断点不在录制范围内')
    spans, current = [], []
    for i, row in enumerate(samples):
        xy = row['xy']
        if current:
            prev = samples[current[-1]]
            dt = row['seconds'] - prev['seconds']
            if (i in cuts or xy is None or not 0 < dt <= .75
                    or math.dist(prev['xy'], xy) > 2 + 30 * dt):
                spans.append(current)
                current = []
        if xy is not None:
            current.append(i)
    if current:
        spans.append(current)
    result = []
    for span in spans:
        anchors = sorted({span[0], span[-1], *set(pins).intersection(span)})
        keys = [span[0]]
        for a, b in zip(anchors, anchors[1:]):
            pts = [samples[i]['xy'] for i in range(a, b+1)]
            keys.extend(a+i for i in simplify(pts, tolerance)[1:])
        coords = [samples[i]['xy'] for i in keys]
        result.append(dict(frames=keys, points=coords))
    return result


def write_json(path, data):
    with path.open('x', encoding='utf8') as out:
        json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)


def describe_frame(frame, ts, filename, vision):
    pose = vision.read(frame, ts) if vision else None
    return dict(file=filename, seconds=ts,
                xy=list(pose[:2]) if pose else None, heading=pose[2] if pose else None)


def export(path, area, samples, vision, **kwargs):
    navigation = None if vision is None else dict(
        region=vision.region, signature=vision.signature, pixels_per_degree=None, radius=None)
    segments = build_draft(samples, **kwargs)
    result = dict(draft=True, area=area, navigation=navigation,
                  segments=segments, frames=samples, trusted=sum(s['xy'] is not None for s in samples))
    write_json(path, result)
    return f"已录 {len(samples)} 帧，可信坐标 {result['trusted']} 帧，连续轨迹 {len(segments)} 段。草稿 {path}"


def record(directory, capture, guard, area, region, seconds, stop=None, log=print):
    if area not in ROUTES or type(seconds) is not int or not 1 <= seconds <= 600:
        raise ValueError('需要选择分区，时间为 1 到 600 秒')
    vision = RouteVision(region) if region else None
    frames = directory / 'frames'
    directory.mkdir(parents=True, exist_ok=False)
    frames.mkdir()
    samples = []
    start = time.monotonic()
    identity = None
    log('只读录制中，按 F12 或 End 结束并保留草稿')
    try:
        while time.monotonic() - start < seconds:
            if guard.is_stopped or (stop and stop.is_set()):
                break
            tick = time.monotonic()
            window = capture.locator.locate(require_visible=True, allow_minimized=False)
            current = window.hwnd, window.pid, window.client_rect
            if identity is not None and identity != current:
                raise RuntimeError('录制窗口或尺寸发生变化')
            identity = current
            packet = capture.capture(window_info=window)
            if not packet.is_foreground or packet.client_rect != window.client_rect:
                raise RuntimeError('录制窗口失焦或尺寸变化')
            check_client(packet.raw_size)
            if guard.is_stopped or (stop and stop.is_set()):
                break
            frame = packet.norm_bgr.copy()
            frame[475:] = 0  # 与本地试跑一样遮去底部账号区
            name = f'{len(samples):05d}.png'
            sample = describe_frame(frame, tick-start, name, vision)
            ok, data = cv2.imencode('.png', frame, [cv2.IMWRITE_PNG_COMPRESSION, 2])
            if not ok:
                raise ValueError('截图编码失败')
            with (frames / name).open('xb') as out:
                out.write(data.tobytes())
            samples.append(sample)
            guard.estop_event.wait(max(0., .2 - (time.monotonic() - tick)))
    finally:
        if samples:
            write_json(frames / 'timestamps.json', [s['seconds'] for s in samples])
            log(export(directory / 'draft.json', area, samples, vision))
    if not samples:
        raise ValueError('没有录到画面')


def analyze(directory, path, area, region, **kwargs):
    files = sorted(directory.glob('*.png'))
    stamps = read_timing(directory, len(files))
    vision = RouteVision(region) if region else None
    samples = [describe_frame(load_reference(f), s, f.name, vision) for f, s in zip(files, stamps)]
    return export(path, area, samples, vision, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--area', required=True, choices=ROUTES)
    parser.add_argument('--region', help='独立底图目录名，不填只收集标定画面')
    parser.add_argument('--seconds', type=int, default=120)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--record', type=Path, help='前台只读录制到新目录')
    mode.add_argument('--frames', type=Path, help='重新分析带 timestamps.json 的 PNG 目录')
    parser.add_argument('--out', type=Path, help='离线输出到新 JSON')
    parser.add_argument('--pin', type=int, nargs='+', default=[], help='保留指定帧号的已定位关键点')
    parser.add_argument('--cut', type=int, nargs='+', default=[], help='从指定帧号另起一段')
    parser.add_argument('--tolerance', type=float, default=1.)
    args = parser.parse_args()
    try:
        if args.frames:
            if not args.out:
                parser.error('离线分析需要 --out')
            print(analyze(args.frames, args.out, args.area, args.region,
                          tolerance=args.tolerance, pins=args.pin, cuts=args.cut))
            return 0
        if args.out or args.pin or args.cut or args.tolerance != 1.:
            parser.error('编辑参数仅用于 --frames')
        if sys.platform != 'win32':
            parser.error('前台录制限 Windows')
        from core.input_ctrl import GameWindowLocator, Win32BitBltCapture, enable_dpi_awareness
        from core.safety import SafetyGuard
        enable_dpi_awareness()
        print('请在 5 秒内切回游戏，手动跑图。按 F12 或 End 结束。', flush=True)
        with SafetyGuard() as guard, Win32BitBltCapture(GameWindowLocator(), require_foreground=True) as cap:
            if not guard.estop_event.wait(5):
                record(args.record, cap, guard, args.area, args.region, args.seconds)
        return 0
    except (ValueError, RuntimeError, OSError, cv2.error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
