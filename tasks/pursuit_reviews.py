"""离线预览专用。按原片编号和时间绑定复核结果，绝不生成操作或推进组末计数。"""
import math


def track_number(replay, begin, end):
    """仅在同一段相对轨迹覆盖整个候选时返回段号。"""
    hz = replay['hz']
    return next((n for n, track in enumerate(replay['tracks'], 1)
                 if track[0]/hz <= begin and end <= (track[0]+(len(track)-3)//2)/hz), None)


def review_rows(name, replay, cues, review):
    part, events = cues['part'], cues['events']
    if (not isinstance(review, dict) or type(review.get('part')) is not int
            or review['part'] != part or not isinstance(review.get('rows'), list)
            or len(review['rows']) != len(events)
            or replay['url'] != f'https://www.bilibili.com/video/BV1mBDYBAELq/?p={part}'):
        raise ValueError(f'{name} 复核表来源或事件数不符')
    limit = replay['groups'][-1]['last']
    result = []
    previous = {}
    for index, (event, row) in enumerate(zip(events, review['rows']), 1):
        if (not isinstance(row, list) or len(row) != 7 or type(row[0]) is not int
                or row[0] != index or row[1:4] != event or row[1] not in ('rise', 'jump', 'glide')
                or any(type(t) not in (float, int) or not math.isfinite(t) for t in row[2:4])
                or not 0 <= row[2] <= row[3]):
            raise ValueError(f'{name} 第 {index} 条复核与原始事件不符')
        _, _, begin, end, verdict, before, after = row
        if (verdict not in ('可见', '相悖') or type(before) is not int or type(after) is not int
                or not 0 <= before <= after <= limit):
            raise ValueError(f'{name} 第 {index} 条复核结论或计数无效')
        # P9 先展示了后段，f4352 回到 26。证据窗可能重叠，各自的起、止读数分别比较。
        insert = part == 9 and begin < 4352/30 and end >= 4052/30
        prev_before, prev_after = previous.get(insert, (0, 0))
        if before < prev_before or after < prev_after:
            raise ValueError(f'{name} 第 {index} 条复核计数倒退')
        previous[insert] = before, after
        result.append(dict(verdict=verdict, before=before, after=after, insert=insert,
                           track=track_number(replay, begin, end)))
    return result
