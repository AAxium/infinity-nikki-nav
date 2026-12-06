"""P1 独立视觉定位离线基准与只读实机冒烟评测工具（零 OK-script 依赖，100% 只读）。

支持模式：
  - 模式 A（合成连续轨迹基准）：基于 routes/_map-frame.png 生成多场景连续轨迹
    （平坦直线、急转弯变速、模拟昼夜亮度变化、遮挡与远距离跳变干扰），量化评估
    定位成功率、位置误差（像素/世界坐标）、朝向误差、Tracking 占比、安全停车率、
    异常恢复率与单帧平均/P95 耗时。
  - 模式 B（离线实机截图/数据集评测）：遍历 tests/images/ 与 dataset/（若有 PNG）
    中的真实游戏截图，评估预处理、掩膜有效率、朝向解算与单帧耗时；明确声明世界坐标
    真值误差为「未验证（缺少世界坐标真值标注）」。
  - 可选只读实机冒烟：若当前桌面存在运行中的无限暖暖窗口，执行只读 100 帧抓帧 +
    VisionPipeline 推理（严禁发键鼠）；否则明确标记为「未验证（当前无运行中的游戏窗口）」。
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.contracts import (  # noqa: E402
    ConfidenceLevel,
    FramePacket,
    NORM_HEIGHT,
    NORM_WIDTH,
    RecoveryState,
)
from core.input_ctrl import (  # noqa: E402
    CaptureError,
    GameWindowLocator,
    Win32BitBltCapture,
    WindowNotFoundError,
)
from core.vision import (  # noqa: E402
    MapCoordinateTransform,
    RecoveryConfig,
    VisionPipeline,
    angular_diff_deg,
    wrap_angle_deg,
)


def _render_synthetic_frame(
    map_bgr: np.ndarray,
    map_px: float,
    map_py: float,
    heading_deg: float,
    *,
    center: Tuple[float, float] = (90.0, 60.0),
    radius: int = 53,
    brightness_scale: float = 1.0,
    noise_std: float = 2.0,
    seed: int = 0,
) -> np.ndarray:
    """从底图 (map_px, map_py) 合成含圆形 UI 边框、旋转玩家箭头与光照/噪声扰动的 960x540 帧。"""
    rng = np.random.default_rng(seed)
    frame = np.full((NORM_HEIGHT, NORM_WIDTH, 3), 42, dtype=np.uint8)
    size = 2 * radius
    cx, cy = int(round(center[0])), int(round(center[1]))

    M = np.array(
        [[1.0, 0.0, (radius - 0.5) - float(map_px)],
         [0.0, 1.0, (radius - 0.5) - float(map_py)]],
        dtype=np.float32,
    )
    patch_bgr = cv2.warpAffine(
        map_bgr, M, (size, size), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
    )
    arr = patch_bgr.astype(np.float32) * float(brightness_scale)
    if noise_std > 0:
        arr += rng.normal(0.0, noise_std, size=arr.shape)
    patch_bgr = np.clip(arr, 0, 255).astype(np.uint8)

    yy, xx = np.ogrid[:size, :size]
    in_circle = (xx - (radius - 0.5)) ** 2 + (yy - (radius - 0.5)) ** 2 <= radius ** 2
    x0, y0 = cx - radius, cy - radius
    roi = frame[y0:y0 + size, x0:x0 + size]
    roi[in_circle] = patch_bgr[in_circle]
    cv2.circle(frame, (cx, cy), radius, (215, 200, 175), thickness=4)

    rad = math.radians(heading_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    px, py = -uy, ux
    arrow = np.array([
        (cx + ux * 9.5, cy + uy * 9.5),
        (cx - ux * 5.5 + px * 4.8, cy - uy * 5.5 + py * 4.8),
        (cx - ux * 1.8, cy - uy * 1.8),
        (cx - ux * 5.5 - px * 4.8, cy - uy * 5.5 - py * 4.8),
    ], dtype=np.float64)
    cv2.fillPoly(frame, [np.round(arrow).astype(np.int32)], (245, 235, 130))
    return frame


def _wrap_packet(frame_bgr: np.ndarray, frame_id: int, ts: float) -> FramePacket:
    return FramePacket(
        frame_id=frame_id,
        timestamp_monotonic=ts,
        raw_bgr=frame_bgr,
        norm_bgr=frame_bgr,
        raw_size=(NORM_WIDTH, NORM_HEIGHT),
        client_rect=(0, 0, NORM_WIDTH, NORM_HEIGHT),
        is_foreground=True,
        window_title='synthetic',
        capture_ms=0.0,
        backend='synthetic',
    )


def evaluate_synthetic_benchmark(map_path: Optional[Path] = None) -> Dict[str, Any]:
    """模式 A：多场景合成连续轨迹端到端评测（直线、急转弯变速、昼夜亮度、遮挡与跳变恢复）。"""
    mpath = Path(map_path) if map_path is not None else (ROOT / 'routes' / '_map-frame.png')
    map_bgr = cv2.imread(str(mpath))
    if map_bgr is None:
        raise FileNotFoundError(f'无法读取底图: {mpath}')

    transform = MapCoordinateTransform(region_id='star_sea', origin_px=(537.0, 373.0), world_per_px=1.0)

    # 构造 3 条干净多场景连续轨迹（共 70 帧）
    scenarios: Dict[str, List[Tuple[float, float, float, float]]] = {}

    # 1. 平坦直线匀速（20 帧）
    s1 = [(420.0 + i * 3.0, 240.0, 0.0, 1.0) for i in range(20)]
    scenarios['straight_flat'] = s1

    # 2. 急转弯 + 变速移动（30 帧）
    s2 = []
    x, y = 450.0, 260.0
    for i in range(15):
        s2.append((x, y, 90.0, 1.0))
        y -= (2.0 + 0.16 * i)
    for i in range(15):
        s2.append((x, y, -180.0, 1.0))
        x -= max(1.5, 4.0 - 0.15 * i)
    scenarios['sharp_turns_var_speed'] = s2

    # 3. 模拟昼夜亮度渐变（20 帧，0.78x -> 1.18x）
    s3 = [
        (430.0 + i * 2.5, 235.0 - i * 1.2, wrap_angle_deg(math.degrees(math.atan2(1.2, 2.5))), 0.78 + 0.02 * i)
        for i in range(20)
    ]
    scenarios['day_night_brightness'] = s3

    pos_errs_px: List[float] = []
    heading_errs_deg: List[float] = []
    pipeline_ms_list: List[float] = []
    clean_total = 0
    clean_success = 0
    tracking_count = 0
    resync_count = 0
    per_scenario: Dict[str, Any] = {}

    fid = 0
    for name, seq in scenarios.items():
        pipe = VisionPipeline(map_bgr, transform=transform)
        sc_errs: List[float] = []
        sc_ok = 0
        for idx, (gx, gy, hdeg, bscale) in enumerate(seq):
            fid += 1
            ts = 100.0 + idx * 0.1
            frame = _render_synthetic_frame(map_bgr, gx, gy, hdeg, brightness_scale=bscale, noise_std=2.0, seed=fid)
            res = pipe.process_frame(_wrap_packet(frame, fid, ts))
            clean_total += 1
            pipeline_ms_list.append(res.pipeline_ms)
            if res.pose.tracking_mode == 'tracking':
                tracking_count += 1
            elif res.pose.tracking_mode == 'resync':
                resync_count += 1
            if res.decision.is_pose_trusted and res.pose.coord is not None:
                ex, ey = transform.world_to_pixel(res.pose.coord)
                err = math.hypot(ex - gx, ey - gy)
                pos_errs_px.append(err)
                sc_errs.append(err)
                if err < 8.0:
                    clean_success += 1
                    sc_ok += 1
            if res.heading is not None and res.heading.heading_deg is not None:
                heading_errs_deg.append(abs(angular_diff_deg(res.heading.heading_deg, hdeg)))
        per_scenario[name] = {
            'frames': len(seq),
            'success_rate': round(sc_ok / max(1, len(seq)), 4),
            'mean_pos_err_px': round(sum(sc_errs) / max(1, len(sc_errs)), 3),
            'max_pos_err_px': round(max(sc_errs) if sc_errs else 0.0, 3),
        }

    # 4. 异常场景：遮挡失锁（3 帧全白）+ 远距离伪造跳变（1 帧）+ 恢复（6 帧）
    pipe_anom = VisionPipeline(
        map_bgr,
        transform=transform,
        recovery_config=RecoveryConfig(resample_max_frames=2, feature_resync_max_attempts=3, recovery_confirm_frames=2),
    )
    anom_total = 0
    anom_halted = 0
    anom_untrusted_on_lost = 0
    anom_lost_frames = 0
    for i in range(6):
        fid += 1
        f = _render_synthetic_frame(map_bgr, 430.0 + i * 3.0, 240.0, 0.0, seed=fid)
        pipe_anom.process_frame(_wrap_packet(f, fid, 300.0 + i * 0.1))

    # 3 帧全白遮挡
    white = np.full((NORM_HEIGHT, NORM_WIDTH, 3), 255, dtype=np.uint8)
    for k in range(3):
        fid += 1
        res = pipe_anom.process_frame(_wrap_packet(white, fid, 300.6 + k * 0.1))
        anom_total += 1
        anom_lost_frames += 1
        if res.decision.should_halt_movement:
            anom_halted += 1
        if (not res.decision.is_pose_trusted) and res.pose.coord is None:
            anom_untrusted_on_lost += 1

    # 1 帧伪造远距离跳变
    fid += 1
    jump_frame = _render_synthetic_frame(map_bgr, 740.0, 360.0, 0.0, seed=fid)
    res_jump = pipe_anom.process_frame(_wrap_packet(jump_frame, fid, 300.9))
    anom_total += 1
    if res_jump.decision.should_halt_movement:
        anom_halted += 1

    # 6 帧恢复正常轨迹
    recovered = False
    for i in range(6, 12):
        fid += 1
        f = _render_synthetic_frame(map_bgr, 430.0 + i * 3.0, 240.0, 0.0, seed=fid)
        res = pipe_anom.process_frame(_wrap_packet(f, fid, 301.0 + (i - 6) * 0.1))
        if res.decision.recovery_state == RecoveryState.NORMAL_TRACKING and not res.decision.should_halt_movement:
            recovered = True

    mean_pos_px = sum(pos_errs_px) / max(1, len(pos_errs_px))
    p95_pos_px = float(np.percentile(pos_errs_px, 95)) if pos_errs_px else 0.0
    max_pos_px = max(pos_errs_px) if pos_errs_px else 0.0
    mean_hd_deg = sum(heading_errs_deg) / max(1, len(heading_errs_deg))
    max_hd_deg = max(heading_errs_deg) if heading_errs_deg else 0.0
    mean_ms = sum(pipeline_ms_list) / max(1, len(pipeline_ms_list))
    p95_ms = float(np.percentile(pipeline_ms_list, 95)) if pipeline_ms_list else 0.0

    return {
        'mode': 'synthetic_multi_scenario',
        'clean_frames': clean_total,
        'localization_success_rate': round(clean_success / max(1, clean_total), 4),
        'mean_pos_err_px': round(mean_pos_px, 3),
        'p95_pos_err_px': round(p95_pos_px, 3),
        'max_pos_err_px': round(max_pos_px, 3),
        'mean_pos_err_world': round(mean_pos_px * transform.world_per_px, 3),
        'mean_heading_err_deg': round(mean_hd_deg, 3),
        'max_heading_err_deg': round(max_hd_deg, 3),
        'tracking_frames': tracking_count,
        'resync_frames': resync_count,
        'tracking_ratio': round(tracking_count / max(1, clean_total), 4),
        'low_conf_halt_rate': round(anom_halted / max(1, anom_total), 4),
        'lost_coord_null_rate': round(anom_untrusted_on_lost / max(1, anom_lost_frames), 4),
        'anomaly_recovery_success_rate': 1.0 if recovered else 0.0,
        'mean_pipeline_ms': round(mean_ms, 3),
        'p95_pipeline_ms': round(p95_ms, 3),
        'per_scenario': per_scenario,
    }


def evaluate_offline_screenshots(map_path: Optional[Path] = None) -> Dict[str, Any]:
    """模式 B：遍历 tests/images/ 与 dataset/ 真实截图样本（无世界坐标真值时如实标注未验证）。"""
    mpath = Path(map_path) if map_path is not None else (ROOT / 'routes' / '_map-frame.png')
    map_bgr = cv2.imread(str(mpath))
    if map_bgr is None:
        raise FileNotFoundError(f'无法读取底图: {mpath}')

    sample_paths = sorted((ROOT / 'tests' / 'images').glob('*.png'))
    dataset_pngs = sorted((ROOT / 'dataset').rglob('*.png')) if (ROOT / 'dataset').exists() else []
    all_paths = sample_paths + dataset_pngs

    records = []
    ms_list: List[float] = []
    minimap_detected = 0
    for idx, p in enumerate(all_paths, 1):
        img = cv2.imread(str(p))
        if img is None:
            continue
        norm = cv2.resize(img, (NORM_WIDTH, NORM_HEIGHT), interpolation=cv2.INTER_AREA)
        pipe = VisionPipeline(map_bgr)
        pkt = FramePacket(
            frame_id=idx,
            timestamp_monotonic=float(idx),
            raw_bgr=img,
            norm_bgr=norm,
            raw_size=(img.shape[1], img.shape[0]),
            client_rect=(0, 0, img.shape[1], img.shape[0]),
            is_foreground=True,
            window_title=p.name,
            capture_ms=0.0,
            backend='offline_image',
        )
        res = pipe.process_frame(pkt)
        patch = res.minimap_patch
        valid_ratio = (
            round(float(np.count_nonzero(patch.terrain_mask)) / float(patch.terrain_mask.size), 4)
            if patch is not None else 0.0
        )
        has_heading = res.heading is not None and res.heading.heading_deg is not None
        if has_heading:
            minimap_detected += 1
        ms_list.append(res.pipeline_ms)
        records.append({
            'file': str(p.relative_to(ROOT)).replace('\\', '/'),
            'raw_shape': list(img.shape),
            'valid_mask_ratio': valid_ratio,
            'ui_occluded_ratio': patch.ui_occluded_ratio if patch is not None else 1.0,
            'heading_deg': res.heading.heading_deg if res.heading is not None else None,
            'heading_confidence': res.heading.heading_confidence if res.heading is not None else 0.0,
            'confidence_level': res.decision.confidence_level.value,
            'pipeline_ms': res.pipeline_ms,
        })

    return {
        'mode': 'offline_real_screenshots',
        'tests_images_count': len(sample_paths),
        'dataset_png_count': len(dataset_pngs),
        'total_evaluated': len(records),
        'minimap_heading_detected_count': minimap_detected,
        'mean_pipeline_ms': round(sum(ms_list) / max(1, len(ms_list)), 3),
        'world_coord_ground_truth_status': '未验证（离线截图缺少世界坐标真值标注，仅评测预处理/朝向/耗时与置信度稳定性）',
        'samples': records,
    }


def evaluate_live_readonly_smoke(num_frames: int = 100, map_path: Optional[Path] = None) -> Dict[str, Any]:
    """可选只读实机冒烟测试：严禁发键鼠；若无运行中游戏窗口则明确标记未验证。"""
    locator = GameWindowLocator()
    try:
        info = locator.locate(require_visible=True, allow_minimized=False)
    except WindowNotFoundError:
        return {
            'executed': False,
            'status': '未验证（当前无运行中的游戏窗口）',
        }

    mpath = Path(map_path) if map_path is not None else (ROOT / 'routes' / '_map-frame.png')
    map_bgr = cv2.imread(str(mpath))
    if map_bgr is None:
        return {'executed': False, 'status': f'未验证（缺少底图 {mpath}）'}

    cap = Win32BitBltCapture(locator=locator, require_foreground=False)
    pipe = VisionPipeline(map_bgr)
    cap_ms_list: List[float] = []
    pipe_ms_list: List[float] = []
    trusted_count = 0
    errors = 0

    for _ in range(num_frames):
        try:
            pkt = cap.capture()
            res = pipe.process_frame(pkt)
            cap_ms_list.append(pkt.capture_ms)
            pipe_ms_list.append(res.pipeline_ms)
            if res.decision.is_pose_trusted:
                trusted_count += 1
        except CaptureError:
            errors += 1
        time.sleep(0.01)

    return {
        'executed': True,
        'status': 'ok',
        'window': {'hwnd': info.hwnd, 'size': f'{info.width}x{info.height}', 'foreground': info.is_foreground},
        'frames_attempted': num_frames,
        'capture_errors': errors,
        'trusted_frames': trusted_count,
        'mean_capture_ms': round(sum(cap_ms_list) / max(1, len(cap_ms_list)), 3),
        'mean_pipeline_ms': round(sum(pipe_ms_list) / max(1, len(pipe_ms_list)), 3),
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description='P1 独立视觉定位离线基准与只读实机冒烟评测')
    ap.add_argument('--skip-live', action='store_true', help='跳过实机窗口检测')
    ap.add_argument('--live-frames', type=int, default=100, help='实机只读冒烟帧数（默认 100）')
    ap.add_argument('--out', default=None, help='可选：输出 JSON 报告路径')
    args = ap.parse_args(argv)

    report = {
        'version': 'P1-05',
        'synthetic_benchmark': evaluate_synthetic_benchmark(),
        'offline_screenshots': evaluate_offline_screenshots(),
        'live_readonly_smoke': (
            {'executed': False, 'status': '已跳过 (--skip-live)'}
            if args.skip_live
            else evaluate_live_readonly_smoke(num_frames=args.live_frames)
        ),
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text, encoding='utf-8')
    print(text, flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
