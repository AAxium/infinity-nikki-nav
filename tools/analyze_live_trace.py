"""运动控制遥测 JSONL 只读分析工具（零 OK-script / PySide6 / pynput 依赖）。

输入 `start_nav.py --trace-movement` 生成的 `cache/live_traces/trace_<timestamp>.jsonl`，
量化输出：
  - 平均航向误差（mean_abs_heading_err_deg / p95_abs_heading_err_deg）
  - 转向符号翻转次数与翻转频率（steer_sign_flips / steer_flip_rate_hz，画龙/振荡指标）
  - 有效奔跑占比（effective_run_ratio：NAVIGATING 中持续前进且 2s 位移达标占比）
  - 卡死脱困次数与各级别触发计数（stuck_recovery_events / recovery_stage_entries，recovery_stage_counts 保留帧数）
  - 采集完成数与平均单点采集耗时（collections_completed / mean_collection_time_sec）
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.cli_encoding import configure_utf8_streams  # noqa: E402


def analyze_trace_records(
    records: Sequence[Dict[str, Any]],
    *,
    effective_disp_threshold: float = 1.5,
    steer_deadzone_px: float = 1.0,
) -> Dict[str, Any]:
    """对已解析的运动遥测记录序列计算量化调参指标。"""
    total = len(records)
    if total == 0:
        return {
            'schema_version': 'live_trace_analysis_v1',
            'total_samples': 0,
            'duration_sec': 0.0,
            'mean_abs_heading_err_deg': 0.0,
            'p95_abs_heading_err_deg': 0.0,
            'steer_sign_flips': 0,
            'steer_flip_rate_hz': 0.0,
            'navigating_samples': 0,
            'effective_run_ratio': 0.0,
            'stuck_recovery_events': 0,
            'recovery_stage_counts': {},
            'recovery_stage_entries': {},
            'collections_completed': 0,
            'mean_collection_time_sec': None,
        }

    ts_list = [float(r.get('ts', 0.0)) for r in records]
    duration_sec = max(0.0, ts_list[-1] - ts_list[0]) if len(ts_list) >= 2 else 0.0

    abs_errs: List[float] = []
    steer_flips = 0
    prev_steer_sign = 0

    nav_samples = 0
    effective_run_samples = 0

    stuck_events = 0
    prev_stage = 'NONE'
    stage_counts: Dict[str, int] = {}
    stage_entries: Dict[str, int] = {}
    prev_segment = None

    collection_times: List[float] = []
    prev_collected = int(records[0].get('collections_succeeded', 0) or 0)
    last_collect_ts = ts_list[0]

    for r in records:
        ts = float(r.get('ts', 0.0))
        state = str(r.get('state', ''))
        err = r.get('heading_err_deg')
        if err is not None:
            abs_errs.append(abs(float(err)))

        steer_dx = float(r.get('steer_dx', 0.0) or 0.0)
        segment = (r.get('region_id'), r.get('active_target_id'))
        if state != 'NAVIGATING' or segment != prev_segment:
            prev_steer_sign = 0
        prev_segment = segment
        if state == 'NAVIGATING' and steer_dx and abs(steer_dx) >= float(steer_deadzone_px):
            cur_sign = 1 if steer_dx > 0.0 else -1
            if prev_steer_sign != 0 and cur_sign != prev_steer_sign:
                steer_flips += 1
            prev_steer_sign = cur_sign

        if state == 'NAVIGATING':
            nav_samples += 1
            fwd = bool(r.get('forward_held', False))
            disp_2s = float(r.get('displacement_2s', 0.0) or 0.0)
            if fwd and disp_2s >= float(effective_disp_threshold):
                effective_run_samples += 1

        stage = str(r.get('recovery_stage') or 'NONE')
        if stage != 'NONE':
            stage_counts[stage] = stage_counts.get(stage, 0) + 1
            if stage != prev_stage:
                stage_entries[stage] = stage_entries.get(stage, 0) + 1
            if prev_stage == 'NONE':
                stuck_events += 1
        prev_stage = stage

        cur_collected = int(r.get('collections_succeeded', prev_collected) or 0)
        if cur_collected > prev_collected:
            delta_cnt = cur_collected - prev_collected
            dt_collect = max(0.0, ts - last_collect_ts)
            per_item = dt_collect / float(delta_cnt)
            for _ in range(delta_cnt):
                collection_times.append(per_item)
            prev_collected = cur_collected
            last_collect_ts = ts

    abs_errs_sorted = sorted(abs_errs)
    mean_err = sum(abs_errs_sorted) / len(abs_errs_sorted) if abs_errs_sorted else 0.0
    p95_idx = min(len(abs_errs_sorted) - 1, int(round(0.95 * (len(abs_errs_sorted) - 1)))) if abs_errs_sorted else 0
    p95_err = abs_errs_sorted[p95_idx] if abs_errs_sorted else 0.0

    flip_rate_hz = (steer_flips / duration_sec) if duration_sec > 1e-6 else 0.0
    eff_run_ratio = (effective_run_samples / float(nav_samples)) if nav_samples > 0 else 0.0
    mean_col_sec = (sum(collection_times) / len(collection_times)) if collection_times else None

    return {
        'schema_version': 'live_trace_analysis_v1',
        'total_samples': total,
        'duration_sec': round(duration_sec, 3),
        'mean_abs_heading_err_deg': round(mean_err, 3),
        'p95_abs_heading_err_deg': round(p95_err, 3),
        'steer_sign_flips': int(steer_flips),
        'steer_flip_rate_hz': round(flip_rate_hz, 4),
        'navigating_samples': int(nav_samples),
        'effective_run_ratio': round(eff_run_ratio, 4),
        'stuck_recovery_events': int(stuck_events),
        'recovery_stage_counts': stage_counts,
        'recovery_stage_entries': stage_entries,
        'collections_completed': len(collection_times),
        'mean_collection_time_sec': round(mean_col_sec, 3) if mean_col_sec is not None else None,
    }


def analyze_trace_file(
    trace_path: Path,
    *,
    effective_disp_threshold: float = 1.5,
    steer_deadzone_px: float = 1.0,
) -> Dict[str, Any]:
    """读取 JSONL 文件并返回分析结果字典。"""
    p = Path(trace_path)
    if not p.is_file():
        raise FileNotFoundError(f'遥测文件不存在: {p}')
    records: List[Dict[str, Any]] = []
    for raw_line in p.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        records.append(json.loads(line))
    res = analyze_trace_records(
        records,
        effective_disp_threshold=effective_disp_threshold,
        steer_deadzone_px=steer_deadzone_px,
    )
    res['trace_file'] = str(p.resolve())
    return res


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='分析 start_nav.py --trace-movement 录制的运动控制 JSONL 遥测')
    parser.add_argument('trace_file', type=str, help='JSONL 遥测文件路径（如 cache/live_traces/trace_*.jsonl）')
    parser.add_argument('--effective-disp', type=float, default=1.5, help='有效奔跑 2s 位移阈值（世界单位）')
    parser.add_argument('--steer-deadzone', type=float, default=1.0, help='统计转向翻转的最小像素幅值')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    configure_utf8_streams()
    args = build_arg_parser().parse_args(argv)
    report = analyze_trace_file(
        Path(args.trace_file),
        effective_disp_threshold=float(args.effective_disp),
        steer_deadzone_px=float(args.steer_deadzone),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
