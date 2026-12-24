"""从本地分批复核表提取结论和计数，生成可审核的离线预览数据。"""
import argparse
import csv
import json
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tasks.pursuit_reviews import review_rows, track_number

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ('source area id kind start end segment target scene before_count after_count '
          'before_landmark after_landmark evidence_s verdict notes').split()


def read_table(path):
    with path.open(encoding='utf-8-sig', newline='') as file:
        reader = csv.reader(file, strict=True)
        if next(reader, None) != FIELDS:
            raise ValueError(f'{path.name} 表头与交接单不符')
        rows = list(reader)
    if any(len(row) != len(FIELDS) for row in rows):
        raise ValueError(f'{path.name} 列数不符')
    return rows


def collect(root, name, replay, cues):
    part = cues['part']
    key = f'p{part:02d}'
    template = read_table(root/'templates'/f'{key}.csv')
    if len(template) != len(cues['events']):
        raise ValueError(f'{name} 模板事件数不符')
    found = {}
    for path in sorted(root.glob(f'{key}-*/review.csv')):
        batch = re.fullmatch(fr'{key}-([0-9]{{3}})-([0-9]{{3}})', path.parent.name)
        if not batch:
            raise ValueError(f'{name} 批次编号无效')
        first, last = map(int, batch.groups())
        rows = read_table(path)
        if not 1 <= first <= last <= len(template) or len(rows) != last-first+1:
            raise ValueError(f'{name} 批次范围与行数不符')
        for j, row in enumerate(rows, first):
            if j in found or row[:9] != template[j-1][:9]:
                raise ValueError(f'{name} 第 {j} 条重复或原始九列发生变化')
            kind, begin, end = cues['events'][j-1]
            track = track_number(replay, begin, end)
            target = next((g['last'] for g in replay['groups'] if begin <= g['observed']), None)
            # 组名可能在后续校准中修订，只与当时模板核对，不复制旧名称。
            if (row[:4] != [f'BV1mBDYBAELq_p{part}.mp4', name, str(j), kind]
                    or float(row[4]) != begin or float(row[5]) != end
                    or row[6] != (str(track) if track else '') or row[7] != str(target)):
                raise ValueError(f'{name} 第 {j} 条与当前攻略或轨迹不符')
            if (not all(re.fullmatch(r'0|[1-9][0-9]?', x) for x in row[9:11])
                    or any(not x.strip() for x in row[11:14])):
                raise ValueError(f'{name} 第 {j} 条缺少计数、地标或时间证据')
            found[j] = [j, kind, begin, end, row[14], int(row[9]), int(row[10])]
    result = dict(part=part, rows=[found[j] for j in sorted(found)])
    review_rows(name, replay, cues, result)
    return result


def build(root):
    routes = json.loads((ROOT/'routes/pursuit.json').read_text('utf8'))['routes']
    cues = json.loads((ROOT/'routes/pursuit_cues.json').read_text('utf8'))
    if routes.keys() != cues.keys() or {c['part'] for c in cues.values()} != set(range(1,18)):
        raise ValueError('分区或分 P 不齐')
    return {name:collect(root, name, routes[name]['replay'], cue) for name, cue in cues.items()}


def render(data):
    # 每条一行，保留原编号，便于发现单条结论和时间变化。
    areas = []
    for name, item in data.items():
        rows = ',\n'.join('    '+json.dumps(row, ensure_ascii=False) for row in item['rows'])
        areas.append(f'  {json.dumps(name, ensure_ascii=False)}: {{"part": {item["part"]}, "rows": [\n{rows}\n  ]}}')
    return '{\n'+',\n'.join(areas)+'\n}\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batches', type=Path, help='含 templates 和分批 review.csv 的交接目录')
    parser.add_argument('--out', type=Path, help='新 JSON 文件。省略时检查与仓库内置数据是否一致')
    args = parser.parse_args()
    try:
        data = build(args.batches)
        if args.out:
            with args.out.open('x', encoding='utf8') as file:
                file.write(render(data))
        elif data != json.loads((ROOT/'routes/pursuit_cue_reviews.json').read_text('utf8')):
            raise ValueError('本地复核与内置结果存在差异，请生成新文件并抽检')
        print(f'已核对 {len(data)} 个分区，共 {sum(len(v["rows"]) for v in data.values())} 条复核记录')
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
