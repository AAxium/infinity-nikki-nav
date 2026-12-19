"""Offline pursuit readiness checks. This command never creates a live device."""
import argparse
import json
from itertools import repeat
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from examples.build_pursuit_checks import build
from start_flow import Replay, load_profile, run
from tasks.pursuit import KNOWLEDGE, preflight


def calibration_plan(area):
    route = KNOWLEDGE['routes'][area]
    replay = route['replay']
    markers = ['Card', 'Region', 'Pickup', 'Complete', 'count/0']
    if route['abilities']:
        markers.extend(['Page1', 'Page2', 'Page3', 'Page4', 'Loaded'])
        for ability in route['abilities']:
            markers.extend([f'icon/{ability}', f'active/{ability}'])
    markers.extend(f'unlocked/{name}' for name in route['nodes'])
    legs = []
    for group in replay['groups']:
        count = group['last']
        markers.extend([f'landmark/{count}', f'count/{count}'])
        legs.append(dict(checkpoint=count, scene=group['scene'], reference_s=group['near'],
                         reference_url=replay['url'] + '&t=' + str(max(0, int(group['near']) - 2))))
    if legs[-1]['checkpoint'] < 40:
        markers.extend(['landmark/40', 'count/40'])
        legs.append(dict(checkpoint=40, scene=None, reference_s=None, reference_url=None))
    return dict(area=area, region=route['region'], abilities=route['abilities'],
                required_nodes=route['nodes'], marker_names=markers, groups=legs)


def write_plans(directory, areas):
    directory.mkdir(parents=True, exist_ok=False)
    index = ['# 星光的追寻 · 实机标定清单', '',
             '清单仅列采集目标，不包含动作或实机配置。分区时间以攻略片为准。', '',
             '| 分区 | 能力 | 攻略末次读数 | 计数检查点 |',
             '| --- | --- | ---: | ---: |']
    for area in areas:
        plan = calibration_plan(area)
        groups = plan['groups']
        count = KNOWLEDGE['routes'][area]['replay']['groups'][-1]['last']
        filename = area + '.json'
        (directory / filename).write_text(json.dumps(plan, ensure_ascii=False, indent=2), 'utf8')
        skills = '、'.join(plan['abilities']) or '待核对地形互动'
        index.append(f'| [{area}]({filename}) | {skills} | {count}/40 | {len(groups)} |')
    index.extend(['', '每个地标需核对朝向、楼层、到达画面和可退回位置。所有 count 标记使用同一框。'
                  '能力仅框选界面图标和生效状态，不框选角色穿搭。未知项留空待实测。'])
    (directory / 'index.md').write_text('\n'.join(index) + '\n', 'utf8')


def verify(folder, area):
    receipts = build(folder, area)
    config, markers = load_profile(folder / 'profile.json')
    result = preflight(config, markers, area)
    device = Replay(folder / 'frames')
    events = []
    if run(config, markers, device, events.append) != 'completed':
        raise RuntimeError(f'{area} 未完成模拟')
    result['simulated_inputs'] = len(device.sent)
    # Repeat the previous counter after the middle group to simulate a missed pickup.
    counts = list(receipts)
    mid = len(counts) // 2
    missed = counts[mid]
    device = Replay(folder / 'frames')
    files = list(device.frames)
    device.frames = iter(files[:receipts[missed]] + list(repeat(files[receipts[counts[mid-1]]], 70)))
    try:
        run(config, markers, device, events.append)
    except TimeoutError as exc:
        if f'结晶计数 {missed}/40' not in str(exc) or len(device.sent) != mid + 1:
            raise
        result['stopped_at'] = missed
    else:
        raise RuntimeError('漏拾时错误继续')
    result['source_count'] = KNOWLEDGE['routes'][area]['replay']['groups'][-1]['last']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--plan', type=Path, help='生成不可执行的分区标定清单')
    mode.add_argument('--simulate', type=Path, help='新目录，保存离线样例与验证报告')
    mode.add_argument('--profile', type=Path, help='仅检查已有追寻配置和模板')
    parser.add_argument('--area', choices=KNOWLEDGE['routes'])
    args = parser.parse_args()
    if args.plan:
        write_plans(args.plan, [args.area] if args.area else KNOWLEDGE['routes'])
        print(args.plan / 'index.md')
        return
    if args.profile:
        config, markers = load_profile(args.profile)
        spec = config['pursuit']
        cards = [spec['area']] if 'sections' in spec else list(dict.fromkeys(spec['cards'].values()))
        if not cards:
            parser.error('追寻卡为空')
        selected = [args.area] if args.area else cards
        result = dict(simulation=bool(config.get('simulation')), draft=bool(config.get('draft')),
                      routes=[preflight(config, markers, a) for a in selected])
    else:
        args.simulate.mkdir(parents=True, exist_ok=False)
        selected = [args.area] if args.area else KNOWLEDGE['routes']
        result = dict(simulation=True, routes=[verify(args.simulate / a, a) for a in selected])
        (args.simulate / 'results.json').write_text(
            json.dumps(result, ensure_ascii=False, indent=2), 'utf8')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
