"""纯离线大地图帧自动提取工具（零 OK-script、零 PySide6、零 pynput 依赖）。

扫描跑图录像，自动识别玩家按 M 键打开大地图（切换传送点/查看路线）时的清晰大地图画面帧：
  - 排除大世界跑动画面（存在左上角圆形小地图外环且非大地图布局）；
  - 依据大地图界面特征（无小地图圆环、画面边缘/色彩饱和度与纹理清晰度、过滤过渡模糊帧与重复帧）筛选候选帧；
  - 按时间段/视频章节规则归档至 maps/raw/miraland/ 与 maps/raw/firework_isles/，
    并在 cache/map_extract_diag/ 输出诊断缩略图与量化统计报告。
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.vision import FrameNormalizer, discover_videos_in_dir  # noqa: E402


def _has_open_world_minimap_circle(norm_gray: np.ndarray) -> bool:
    """检测左上角是否存在大世界圆形小地图外环（存在则说明处于大世界，而非大地图界面）。"""
    h, w = norm_gray.shape[:2]
    roi = norm_gray[0:min(h, 175), 0:min(w, 210)]
    if roi.shape[0] < 60 or roi.shape[1] < 60:
        return False
    blur = cv2.GaussianBlur(roi, (5, 5), 1.2)
    circles = cv2.HoughCircles(
        blur,
        cv2.HOUGH_GRADIENT,
        dp=1.2,
        minDist=35,
        param1=80,
        param2=22,
        minRadius=38,
        maxRadius=64,
    )
    if circles is None:
        return False
    for c in circles[0]:
        cx, cy, r = float(c[0]), float(c[1]), float(c[2])
        # 实测大世界小地图圆心约在 (90, 60..85), 半径 ~45..58
        if 60.0 <= cx <= 125.0 and 40.0 <= cy <= 105.0 and 38.0 <= r <= 64.0:
            return True
    return False


def _count_top_right_hud_icons(norm_hsv: np.ndarray) -> int:
    """统计右上角大世界功能栏区域（x: 580..815, y: 15..68）的亮白图标连通分量数。"""
    h, w = norm_hsv.shape[:2]
    y0, y1 = min(h, 15), min(h, 68)
    x0, x1 = min(w, 580), min(w, 815)
    if y1 <= y0 or x1 <= x0:
        return 0
    tr = norm_hsv[y0:y1, x0:x1]
    white = ((tr[:, :, 2] > 215) & (tr[:, :, 1] < 55)).astype(np.uint8)
    n_labels, _, stats, _ = cv2.connectedComponentsWithStats(white)
    return sum(1 for i in range(1, n_labels) if 6 <= int(stats[i, cv2.CC_STAT_AREA]) <= 400)


def _measure_map_ui_signature(norm_hsv: np.ndarray) -> Tuple[float, float]:
    """检测大地图界面特有 UI 签名：左下角金色缩放滑条比例与左上角「地图」亮白标题比例。"""
    h, w = norm_hsv.shape[:2]
    bl = norm_hsv[min(h, 500):min(h, 538), min(w, 12):min(w, 208)]
    if bl.size > 0:
        bl_gold = float(
            np.mean(
                (bl[:, :, 0] >= 10)
                & (bl[:, :, 0] <= 32)
                & (bl[:, :, 1] >= 70)
                & (bl[:, :, 2] >= 140)
            )
        )
    else:
        bl_gold = 0.0

    tl = norm_hsv[min(h, 8):min(h, 44), min(w, 14):min(w, 110)]
    if tl.size > 0:
        tl_white = float(np.mean((tl[:, :, 2] > 210) & (tl[:, :, 1] < 65)))
    else:
        tl_white = 0.0
    return bl_gold, tl_white


def is_full_map_screen(
    frame_bgr: np.ndarray,
    *,
    min_sharpness: float = 45.0,
) -> Tuple[bool, Dict[str, float]]:
    """判断单帧是否为清晰的《无限暖暖》大地图界面（非大世界小地图、非黑屏/白屏、非模糊过渡帧）。"""
    normalizer = FrameNormalizer()
    norm = normalizer.normalize(frame_bgr).frame_bgr
    h, w = norm.shape[:2]
    gray = cv2.cvtColor(norm, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(norm, cv2.COLOR_BGR2HSV)

    # 1. 排除黑屏/过曝白屏过渡帧
    mean_v = float(hsv[:, :, 2].mean())
    if mean_v < 28.0 or mean_v > 240.0:
        return False, {'mean_v': round(mean_v, 2), 'reason_code': 1.0}

    # 2. 排除大世界跑动画面（左上角小地图圆环 或 右上角大世界功能图标排）
    if _has_open_world_minimap_circle(gray):
        return False, {'mean_v': round(mean_v, 2), 'has_minimap': 1.0}

    tr_hud_icons = _count_top_right_hud_icons(hsv)
    if tr_hud_icons >= 10:
        return False, {'mean_v': round(mean_v, 2), 'tr_hud_icons': float(tr_hud_icons)}

    # 3. 校验大地图界面正向 UI 签名（左下角金色缩放滑条），排除普通 3D 过场/无小地图大世界帧
    bl_gold, tl_white = _measure_map_ui_signature(hsv)
    if bl_gold < 0.012:
        return False, {
            'mean_v': round(mean_v, 2),
            'bl_gold': round(bl_gold, 4),
            'tl_white': round(tl_white, 4),
            'tr_hud_icons': float(tr_hud_icons),
        }

    # 4. 中心地图区域清晰度（Laplacian 方差）与非纯色纹理检测
    cy0, cy1 = int(h * 0.12), int(h * 0.86)
    cx0, cx1 = int(w * 0.16), int(w * 0.86)
    center_gray = gray[cy0:cy1, cx0:cx1]
    sharpness = float(cv2.Laplacian(center_gray, cv2.CV_64F).var())
    if sharpness < float(min_sharpness):
        return False, {'sharpness': round(sharpness, 2), 'mean_v': round(mean_v, 2), 'bl_gold': round(bl_gold, 4)}

    # 5. 大地图色彩与边缘纹理密度校验（过滤单调加载页/纯色弹窗）
    center_hsv = hsv[cy0:cy1, cx0:cx1]
    s_mean = float(center_hsv[:, :, 1].mean())
    v_std = float(center_hsv[:, :, 2].std())
    if v_std < 18.0 or s_mean > 165.0:
        return False, {'sharpness': round(sharpness, 2), 's_mean': round(s_mean, 2), 'v_std': round(v_std, 2)}

    edges = cv2.Canny(center_gray, 50, 140)
    edge_ratio = float(np.mean(edges > 0))
    if not (0.015 <= edge_ratio <= 0.32):
        return False, {'sharpness': round(sharpness, 2), 'edge_ratio': round(edge_ratio, 4)}

    return True, {
        'sharpness': round(sharpness, 2),
        'mean_v': round(mean_v, 2),
        's_mean': round(s_mean, 2),
        'v_std': round(v_std, 2),
        'edge_ratio': round(edge_ratio, 4),
        'bl_gold': round(bl_gold, 4),
        'tl_white': round(tl_white, 4),
        'tr_hud_icons': float(tr_hud_icons),
    }


def _classify_region_for_video(video_name: str, time_ratio: float) -> str:
    """根据视频名与时间进度粗分候选区域（上集末段含花焰群岛，其余归入心愿原野 miraland）。"""
    lower = video_name.lower()
    if 'firework' in lower or '花焰' in video_name:
        return 'firework_isles'
    if '星海' in video_name or 'star_sea' in lower:
        return 'star_sea'
    # 「星光的追寻全地图收集跟跑教程_上.mp4」底部章节栏 6 段中第 6 段为花焰群岛（约 >= 82% 进度）
    if ('_上' in video_name or '上.' in video_name) and time_ratio >= 0.80:
        return 'firework_isles'
    return 'miraland'


def _is_duplicate_frame(img_bgr: np.ndarray, kept_thumbs: List[np.ndarray], diff_thresh: float = 8.5) -> bool:
    thumb = cv2.resize(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA)
    for prev in kept_thumbs:
        mad = float(np.mean(np.abs(thumb.astype(np.float32) - prev.astype(np.float32))))
        if mad < diff_thresh:
            return True
    return False


def extract_map_frames_from_videos(
    video_paths: Sequence[str | Path],
    *,
    raw_maps_root: str | Path = Path('maps/raw'),
    diag_dir: Optional[str | Path] = Path('cache/map_extract_diag'),
    sample_fps: float = 1.0,
    min_sharpness: float = 45.0,
    dedup_mad_thresh: float = 8.5,
    max_frames_per_region: int = 24,
) -> Dict[str, Any]:
    """扫描一个或多个跑图视频，提取去重后的清晰大地图帧并按区域归档。"""
    raw_root = Path(raw_maps_root)
    diag_path = Path(diag_dir) if diag_dir is not None else None
    if diag_path is not None:
        diag_path.mkdir(parents=True, exist_ok=True)

    kept_thumbs: Dict[str, List[np.ndarray]] = {'miraland': [], 'firework_isles': [], 'star_sea': []}
    saved_files: Dict[str, List[str]] = {'miraland': [], 'firework_isles': [], 'star_sea': []}
    per_video: List[Dict[str, Any]] = []

    for vidx, vp_raw in enumerate(video_paths, start=1):
        vp = Path(vp_raw)
        if not vp.is_file():
            continue
        cap = cv2.VideoCapture(str(vp))
        if not cap.isOpened():
            continue
        try:
            native_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if native_fps <= 0.0 or not math.isfinite(native_fps):
                native_fps = 30.0
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            stride = max(1, int(round(native_fps / max(0.2, float(sample_fps)))))

            sampled = 0
            map_candidates = 0
            saved_this_video = 0
            fidx = 0
            while True:
                if fidx % stride == 0:
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        break
                    sampled += 1
                    is_map, metrics = is_full_map_screen(frame, min_sharpness=min_sharpness)
                else:
                    if not cap.grab():
                        break
                    fidx += 1
                    continue
                if is_map:
                    map_candidates += 1
                    ratio = (fidx / float(max(1, total_frames))) if total_frames > 0 else 0.0
                    region_id = _classify_region_for_video(vp.name, ratio)
                    if (
                        len(saved_files[region_id]) < int(max_frames_per_region)
                        and not _is_duplicate_frame(frame, kept_thumbs[region_id], diff_thresh=dedup_mad_thresh)
                    ):
                        out_dir = raw_root / region_id
                        out_dir.mkdir(parents=True, exist_ok=True)
                        fname = f'v{vidx}_f{fidx:06d}.png'
                        out_file = out_dir / fname
                        cv2.imencode('.png', frame)[1].tofile(str(out_file))
                        saved_files[region_id].append(str(out_file))
                        thumb_g = cv2.resize(
                            cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY),
                            (96, 54),
                            interpolation=cv2.INTER_AREA,
                        )
                        kept_thumbs[region_id].append(thumb_g)
                        saved_this_video += 1

                        if diag_path is not None:
                            thumb_bgr = cv2.resize(frame, (480, 270), interpolation=cv2.INTER_AREA)
                            cv2.imencode('.png', thumb_bgr)[1].tofile(
                                str(diag_path / f'{region_id}_{fname}')
                            )
                fidx += 1

            per_video.append({
                'video': vp.name,
                'total_frames': fidx,
                'sampled_frames': sampled,
                'map_candidates': map_candidates,
                'saved_unique_frames': saved_this_video,
            })
        finally:
            cap.release()

    return {
        'schema_version': 'map_extract_v1',
        'raw_maps_root': str(raw_root),
        'diag_dir': str(diag_path) if diag_path is not None else None,
        'per_video': per_video,
        'extracted_counts': {k: len(v) for k, v in saved_files.items()},
        'saved_files': saved_files,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='从跑图视频离线提取清晰大地图帧（零 OK-script 依赖）')
    parser.add_argument('--video', type=str, default='', help='单个视频路径')
    parser.add_argument('--video-dir', type=str, default='videos', help='视频目录（默认 videos）')
    parser.add_argument('--raw-root', type=str, default='maps/raw', help='输出原始大地图帧根目录')
    parser.add_argument('--diag-dir', type=str, default='cache/map_extract_diag', help='诊断缩略图输出目录')
    parser.add_argument('--sample-fps', type=float, default=1.0, help='抽帧率（默认 1.0 FPS）')
    parser.add_argument('--min-sharpness', type=float, default=45.0, help='清晰度 Laplacian 方差阈值')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    videos = [Path(args.video)] if args.video else discover_videos_in_dir(Path(args.video_dir))
    if not videos:
        print(json.dumps({'status': 'no_videos_found', 'extracted_counts': {}}, ensure_ascii=False, indent=2))
        return 0
    res = extract_map_frames_from_videos(
        videos,
        raw_maps_root=Path(args.raw_root),
        diag_dir=Path(args.diag_dir) if args.diag_dir else None,
        sample_fps=float(args.sample_fps),
        min_sharpness=float(args.min_sharpness),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
