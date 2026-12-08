"""多区域大地图截图自动裁边与多图无缝拼接工具（零 OK-script、零 PySide6、零 pynput 依赖）。

用法示例：
  python tools/build_region_map.py ^
      --region miraland ^
      --input-dir maps/raw/miraland ^
      --out-dir maps/miraland

工作流：
  1. 扫描输入目录中的全屏大地图截图（按文件名排序，支持 .png/.jpg/.jpeg/.bmp/.webp）；
  2. 自动裁除游戏大地图界面左右半透明侧边栏与顶部/底部 UI 栏，保留纯净地图画布；
  3. 单张图直接输出；多张重叠截图使用 ORB 特征匹配（RANSAC 平移估计）+ 相位相关（Phase Correlation）
     回退算法自动计算平移偏移并无缝拼接为单一 _map-frame.png；
  4. 自动生成 _manifest.json（含 width/height/world_width/world_height/origin/file）及空 _stations.json 模板。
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

IMAGE_EXTENSIONS: Tuple[str, ...] = ('.png', '.jpg', '.jpeg', '.bmp', '.webp')


def crop_map_ui(
    img_bgr: np.ndarray,
    *,
    crop_left_ratio: float = 0.14,
    crop_right_ratio: float = 0.10,
    crop_top_ratio: float = 0.08,
    crop_bottom_ratio: float = 0.06,
    target_height: Optional[int] = None,
) -> np.ndarray:
    """裁除大地图界面左右侧边栏与顶部/底部 UI 栏，输出纯净地图画布。"""
    if img_bgr is None or img_bgr.size == 0:
        raise ValueError('输入截图为空')
    h, w = img_bgr.shape[:2]
    x0 = int(round(w * max(0.0, min(0.35, float(crop_left_ratio)))))
    x1 = int(round(w * (1.0 - max(0.0, min(0.35, float(crop_right_ratio))))))
    y0 = int(round(h * max(0.0, min(0.30, float(crop_top_ratio)))))
    y1 = int(round(h * (1.0 - max(0.0, min(0.30, float(crop_bottom_ratio))))))
    if x1 - x0 < 32 or y1 - y0 < 32:
        cropped = img_bgr.copy()
    else:
        cropped = img_bgr[y0:y1, x0:x1].copy()

    if target_height is not None and int(target_height) > 0 and cropped.shape[0] != int(target_height):
        scale = float(target_height) / float(cropped.shape[0])
        new_w = max(32, int(round(cropped.shape[1] * scale)))
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        cropped = cv2.resize(cropped, (new_w, int(target_height)), interpolation=interp)
    return cropped


def estimate_translation_offset(
    ref_bgr: np.ndarray,
    mov_bgr: np.ndarray,
) -> Tuple[float, float, float, str]:
    """估计 mov_bgr 相对于 ref_bgr 的平移偏移 (dx, dy)，即 mov 左上角在 ref 坐标系中的位置。

    优先使用 ORB + RANSAC 平移估计；若特征不足则自动回退至相位相关（Phase Correlation）。
    返回 (dx, dy, confidence, method)。
    """
    ref_g = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2GRAY) if ref_bgr.ndim == 3 else ref_bgr
    mov_g = cv2.cvtColor(mov_bgr, cv2.COLOR_BGR2GRAY) if mov_bgr.ndim == 3 else mov_bgr

    # 1. ORB 特征匹配 + 纯平移鲁棒估计（中值 + 内点过滤）
    orb = cv2.ORB_create(nfeatures=2000)
    kp1, des1 = orb.detectAndCompute(ref_g, None)
    kp2, des2 = orb.detectAndCompute(mov_g, None)
    if des1 is not None and des2 is not None and len(kp1) >= 8 and len(kp2) >= 8:
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
        raw_matches = matcher.knnMatch(des2, des1, k=2)
        good = []
        for pair in raw_matches:
            if len(pair) == 2 and pair[0].distance < 0.78 * pair[1].distance:
                good.append(pair[0])
        if len(good) >= 6:
            pts_mov = np.float32([kp2[m.queryIdx].pt for m in good])
            pts_ref = np.float32([kp1[m.trainIdx].pt for m in good])
            deltas = pts_ref - pts_mov  # mov 点映射到 ref 的平移量 (dx, dy)
            med = np.median(deltas, axis=0)
            dists = np.linalg.norm(deltas - med, axis=1)
            inliers = dists <= 4.0
            n_in = int(np.count_nonzero(inliers))
            inlier_ratio = n_in / float(len(good))
            if n_in >= 6 and inlier_ratio >= 0.35:
                dx, dy = np.mean(deltas[inliers], axis=0)
                return float(dx), float(dy), round(min(1.0, inlier_ratio), 4), 'orb_translation'

    # 2. 相位相关（Phase Correlation）兜底
    mh = min(ref_g.shape[0], mov_g.shape[0])
    mw = min(ref_g.shape[1], mov_g.shape[1])
    r_sub = np.float32(ref_g[:mh, :mw])
    m_sub = np.float32(mov_g[:mh, :mw])
    hanning = cv2.createHanningWindow((mw, mh), cv2.CV_32F)
    (shift_x, shift_y), response = cv2.phaseCorrelate(m_sub, r_sub, hanning)
    return float(shift_x), float(shift_y), round(float(max(0.0, response)), 4), 'phase_correlate'


def stitch_region_map_images(
    images: Sequence[np.ndarray],
    min_confidence: float = 0.15,
) -> Tuple[np.ndarray, int, List[Dict[str, Any]]]:
    """将多张存在重叠的大地图画布按估计平移偏移无缝融合为单张大图。"""
    if not images:
        raise ValueError('至少需提供 1 张地图图像')
    if len(images) == 1:
        return images[0].copy(), 1, [{'index': 0, 'dx': 0.0, 'dy': 0.0, 'confidence': 1.0, 'method': 'single'}]

    # 依次与当前已拼接画布（或前一张参考图）配准，累计全局偏移
    placed: List[Tuple[np.ndarray, float, float]] = [(images[0], 0.0, 0.0)]
    logs: List[Dict[str, Any]] = [{'index': 0, 'dx': 0.0, 'dy': 0.0, 'confidence': 1.0, 'method': 'anchor'}]

    for idx in range(1, len(images)):
        mov = images[idx]
        best_match: Optional[Tuple[float, float, float, str]] = None
        # 优先与前一张相邻图配准，若置信度不足则尝试与已放置图中最高分者配准
        for ref_img, ref_ox, ref_oy in reversed(placed):
            dx, dy, conf, method = estimate_translation_offset(ref_img, mov)
            cand = (ref_ox + dx, ref_oy + dy, conf, method)
            if best_match is None or conf > best_match[2]:
                best_match = cand
            if conf >= 0.45:
                break

        if best_match is not None and best_match[2] >= min_confidence:
            gx, gy, conf, method = best_match
            placed.append((mov, gx, gy))
            logs.append({
                'index': idx,
                'dx': round(gx, 2),
                'dy': round(gy, 2),
                'confidence': conf,
                'method': method,
            })
        else:
            logs.append({
                'index': idx,
                'skipped': True,
                'confidence': best_match[2] if best_match else 0.0,
                'method': best_match[3] if best_match else 'none',
            })

    # 计算全局融合画布尺寸
    min_x = min(int(math.floor(ox)) for _, ox, _ in placed)
    min_y = min(int(math.floor(oy)) for _, _, oy in placed)
    max_x = max(int(math.ceil(ox)) + img.shape[1] for img, ox, _ in placed)
    max_y = max(int(math.ceil(oy)) + img.shape[0] for img, _, oy in placed)

    canvas_w = max(1, max_x - min_x)
    canvas_h = max(1, max_y - min_y)
    acc = np.zeros((canvas_h, canvas_w, 3), dtype=np.float32)
    weight = np.zeros((canvas_h, canvas_w, 1), dtype=np.float32)

    for img, ox, oy in placed:
        ih, iw = img.shape[:2]
        px = int(round(ox)) - min_x
        py = int(round(oy)) - min_y
        # 距离边缘线性羽化权重，消除接缝色差
        wy = np.minimum(np.arange(1, ih + 1, dtype=np.float32), np.arange(ih, 0, -1, dtype=np.float32))
        wx = np.minimum(np.arange(1, iw + 1, dtype=np.float32), np.arange(iw, 0, -1, dtype=np.float32))
        w2d = np.outer(np.minimum(wy, 24.0), np.minimum(wx, 24.0))[:, :, None]
        acc[py:py + ih, px:px + iw] += img.astype(np.float32) * w2d
        weight[py:py + ih, px:px + iw] += w2d

    valid = weight > 0
    out = np.zeros((canvas_h, canvas_w, 3), dtype=np.uint8)
    out[valid[:, :, 0]] = np.clip(acc[valid[:, :, 0]] / weight[valid[:, :, 0]], 0, 255).astype(np.uint8)
    return out, len(placed), logs


def build_region_map(
    region_id: str,
    input_dir: str | Path,
    out_dir: str | Path,
    *,
    crop_left_ratio: float = 0.14,
    crop_right_ratio: float = 0.10,
    crop_top_ratio: float = 0.08,
    crop_bottom_ratio: float = 0.06,
    target_height: Optional[int] = None,
) -> Dict[str, Any]:
    """从输入目录读取单张或多张大地图截图，裁边拼接并输出完整区域底图资产目录。"""
    in_path = Path(input_dir)
    if not in_path.is_dir():
        raise FileNotFoundError(f'输入截图目录不存在: {in_path}')

    img_files = sorted(
        p for p in in_path.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    )
    if not img_files:
        raise ValueError(f'输入目录中未找到任何图像文件: {in_path}')

    cropped_imgs: List[np.ndarray] = []
    for f in img_files:
        raw = cv2.imdecode(np.fromfile(str(f), dtype=np.uint8), cv2.IMREAD_COLOR)
        if raw is None:
            continue
        cropped_imgs.append(
            crop_map_ui(
                raw,
                crop_left_ratio=crop_left_ratio,
                crop_right_ratio=crop_right_ratio,
                crop_top_ratio=crop_top_ratio,
                crop_bottom_ratio=crop_bottom_ratio,
                target_height=target_height,
            )
        )
    if not cropped_imgs:
        raise ValueError(f'输入目录中的图像均无法解码: {in_path}')

    stitched_bgr, stitched_count, stitch_logs = stitch_region_map_images(cropped_imgs)
    oh, ow = stitched_bgr.shape[:2]

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    map_png = out_path / '_map-frame.png'
    cv2.imencode('.png', stitched_bgr)[1].tofile(str(map_png))

    origin = [round(ow * 0.5, 1), round(oh * 0.5, 1)]
    manifest = {
        'region_id': str(region_id),
        'width': int(ow),
        'height': int(oh),
        'world_width': int(ow),
        'world_height': int(oh),
        'origin': origin,
        'file': '_map-frame.png',
        'source_images': [p.name for p in img_files],
        'stitched_count': int(stitched_count),
    }
    manifest_path = out_path / '_manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

    stations_path = out_path / '_stations.json'
    if not stations_path.exists():
        stations_path.write_text(json.dumps({}, ensure_ascii=False, indent=2), encoding='utf-8')

    return {
        'region_id': str(region_id),
        'input_images': len(img_files),
        'stitched_count': int(stitched_count),
        'output_width': int(ow),
        'output_height': int(oh),
        'map_png': str(map_png),
        'manifest_json': str(manifest_path),
        'stations_json': str(stations_path),
        'stitch_logs': stitch_logs,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='大地图全屏截图自动裁边与多图无缝拼接导入工具（零 OK-script 依赖）'
    )
    parser.add_argument('--region', required=True, type=str, help='目标区域 ID，例如 miraland 或 firework_isles')
    parser.add_argument('--input-dir', required=True, type=str, help='原始大地图截图目录')
    parser.add_argument('--out-dir', required=True, type=str, help='输出独立底图资产目录，例如 maps/miraland')
    parser.add_argument('--crop-left', type=float, default=0.14, help='左侧 UI 裁除比例，默认 0.14')
    parser.add_argument('--crop-right', type=float, default=0.10, help='右侧 UI 裁除比例，默认 0.10')
    parser.add_argument('--crop-top', type=float, default=0.08, help='顶部 UI 裁除比例，默认 0.08')
    parser.add_argument('--crop-bottom', type=float, default=0.06, help='底部 UI 裁除比例，默认 0.06')
    parser.add_argument('--target-height', type=int, default=0, help='可选：单张裁后高度归一化（0 表示保持原始分辨率）')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    summary = build_region_map(
        region_id=args.region,
        input_dir=Path(args.input_dir),
        out_dir=Path(args.out_dir),
        crop_left_ratio=float(args.crop_left),
        crop_right_ratio=float(args.crop_right),
        crop_top_ratio=float(args.crop_top),
        crop_bottom_ratio=float(args.crop_bottom),
        target_height=int(args.target_height) if int(args.target_height) > 0 else None,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
