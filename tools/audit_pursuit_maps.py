"""Cross-check route recordings against every other area's map index."""
import argparse
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tasks.pursuit_replay import MAP_LAYOUTS, ReplayLocator, RouteMotion, map_signature
from tools.locate_pursuit import describe_match, frames


def features(root, name, hz, rebuild):
    path = root / (name + '-features.npz')
    video = root / (name + '.mp4')
    if rebuild or not path.exists() or path.stat().st_mtime < video.stat().st_mtime:
        samples = [(t, [map_signature(frame, layout) for layout in MAP_LAYOUTS])
                   for t, frame in frames(video, 0, None, hz)]
        times, vectors = zip(*samples)
        np.savez(path, times=times, vectors=vectors)
    with np.load(path) as data:
        return data['times'], data['vectors']


def evaluate(replay, reference, query, matches=None, sample_times=None):
    times, vectors = reference
    mask = (times >= replay['start']) & (times <= replay['groups'][-1]['observed'])
    locator = ReplayLocator(replay, zip(times[mask], vectors[mask, 0]), minimap=True)
    hits = 0
    for i in range(0, len(query), 256):
        batch = query[i:i+256]
        scores = (batch.reshape(-1, batch.shape[-1]) @ locator.vectors.T)
        for j, score in enumerate(scores.reshape(len(batch), len(MAP_LAYOUTS), -1).max(axis=1), i):
            if sample_times is not None and j and sample_times[j] - sample_times[j - 1] > .75:
                locator.reset()
            match = locator.match_scores(score)
            if matches is not None:
                matches.append(match)
            hits += int(match is not None and match.target is not None)
    return dict(samples=len(query), candidates=locator.candidates, matched=hits)


def select_area(ranking):
    ordered = sorted(ranking, key=ranking.get, reverse=True)
    if ranking[ordered[0]] < 10 or ranking[ordered[0]] < 2 * ranking[ordered[1]]:
        return None
    return ordered[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rebuild', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--split', action='store_true', help='同片错帧自检，偶数索引建库，奇数索引抽样查询')
    mode.add_argument('--video', type=Path, help='识别分区并生成逐帧跟跑报告')
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    if args.report.exists():
        parser.error('报告已存在，请更换输出路径')
    root = ROOT / 'cache/pursuit'
    routes = json.loads((ROOT / 'routes/pursuit.json').read_text(encoding='utf8'))['routes']
    sources = {name: features(root, f'BV1mBDYBAELq_p{i}', 10, args.rebuild)
               for i, name in enumerate(routes, 1)}
    if args.split:
        results = {}
        for area, (_, vectors) in sources.items():
            query = vectors[1::4]
            scores = {
                name: evaluate(routes[name]['replay'], (times[::2], index[::2]), query)['matched']
                for name, (times, index) in sources.items()
            }
            results[area] = dict(samples=len(query), selected=select_area(scores), scores=scores)
        with args.report.open('x', encoding='utf8') as out:
            json.dump(results, out, ensure_ascii=False, indent=2)
        correct = sum(item['selected'] == name for name, item in results.items())
        print(f'同片错帧识别 {correct}/{len(results)}')
        return
    if args.video:
        samples = [(t, [map_signature(f, layout) for layout in MAP_LAYOUTS])
                   for t, f in frames(args.video, 0, None, 2)]
        if not samples:
            parser.error('没有可用的录像画面')
        times, vectors = zip(*samples)
        query = np.stack(vectors)
        matches = {area: [] for area in sources}
        scores = {area: evaluate(routes[area]['replay'], ref, query, matches[area], times)
                  for area, ref in sources.items()}
        ranking = {area: score['matched'] for area, score in scores.items()}
        area = select_area(ranking)
        motion = RouteMotion()
        rows = [describe_match(t, m, motion) for t, m in zip(times, matches[area], strict=True)] if area else []
        summary = dict(area=area, mode='minimap', samples=len(times), matched=ranking.get(area, 0),
                       gaps=sum(r['state'] == 'gap' for r in rows),
                       backtracking_samples=sum(r['motion'] == 'backtracking' for r in rows))
        with args.report.open('x', encoding='utf8') as out:
            json.dump(dict(summary=summary, scores=scores, frames=rows), out, ensure_ascii=False, indent=2)
        print(area or '未能确认分区')
        return
    queries = {name: data[1][::5] for name, data in sources.items()}
    for name in ('mountain-independent', 'BV1EA4kzvE3A_p2', 'BV1EA4kzvE3A_p3'):
        if (root / (name + '.mp4')).exists():
            queries[name] = features(root, name, 2, args.rebuild)[1]
    result = {}
    for area, ref in sources.items():
        result[area] = {name: evaluate(routes[area]['replay'], ref, q)
                        for name, q in queries.items() if name != area}
        print(area, sum(x['matched'] for k, x in result[area].items() if k in routes), flush=True)
    for name in queries.keys() - sources.keys():
        ranking = {area: counts[name]['matched'] for area, counts in result.items()}
        print(name, select_area(ranking), max(ranking.values()))
    with args.report.open('x', encoding='utf8') as out:
        json.dump(result, out, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    main()
