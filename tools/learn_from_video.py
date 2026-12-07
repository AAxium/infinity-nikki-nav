"""纯大世界视觉识别视频学习命令行工具（零 OK-script、零 PySide6、零 pynput 依赖）。

用法示例：
  python tools/learn_from_video.py ^
      --video path/to/gameplay.mp4 ^
      --materials stardust,starlight_crystal ^
      --db data/nav.db ^
      --export-json data/learned_world.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import List, Optional

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.mapping import RegionRegistry, TerrainMap, TerrainType  # noqa: E402
from core.resource import ResourceManager  # noqa: E402
from core.storage import NavDatabase  # noqa: E402
from core.vision import (  # noqa: E402
    CollectibleDetector,
    MapCoordinateTransform,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VisionPipeline,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='从 3D 大世界跑图录像自主学习资源点与可通行走廊（不依赖大地图标记）'
    )
    parser.add_argument('--video', required=True, type=str, help='输入本地跑图视频路径 (.mp4/.mkv/.avi)')
    parser.add_argument(
        '--materials',
        type=str,
        default='stardust,starlight_crystal',
        help='逗号分隔的目标材料类型，默认 stardust,starlight_crystal',
    )
    parser.add_argument('--region', type=str, default='wishfield', help='区域 ID，默认 wishfield')
    parser.add_argument(
        '--map-dir',
        type=str,
        default='maps/wishfield',
        help='独立底图资产目录（含 _manifest.json / _map-frame.png）',
    )
    parser.add_argument(
        '--profiles',
        type=str,
        default='configs/collectible_profiles.json',
        help='大世界采集物视觉特征 JSON 配置文件路径',
    )
    parser.add_argument('--db', type=str, default='data/nav.db', help='输出 SQLite WAL 数据库路径')
    parser.add_argument(
        '--export-json',
        type=str,
        default='data/learned_world.json',
        help='导出独立学习种子 JSON 路径',
    )
    parser.add_argument(
        '--terrain-json',
        type=str,
        default='',
        help='可选：导出更新后的可通行走廊 TerrainMap JSON 路径',
    )
    parser.add_argument('--sample-fps', type=float, default=5.0, help='视频抽帧帧率，默认 5.0 FPS')
    parser.add_argument('--merge-radius', type=float, default=4.0, help='空间聚类去重半径，默认 4.0')
    parser.add_argument('--cell-size', type=float, default=10.0, help='地形网格分辨率，默认 10.0')
    return parser


def run_learn_from_video_cli(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    materials = tuple(m.strip() for m in args.materials.split(',') if m.strip())
    map_dir = Path(args.map_dir)
    manifest_path = map_dir / '_manifest.json'
    if not manifest_path.is_file():
        raise FileNotFoundError(f'缺少底图清单文件: {manifest_path}')

    region = RegionRegistry.from_legacy_manifest(manifest_path, region_id=args.region)
    map_img = None
    if region.base_map_path and Path(region.base_map_path).is_file():
        map_img = cv2.imdecode(np.fromfile(region.base_map_path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if map_img is None:
        fallback_png = map_dir / '_map-frame.png'
        if fallback_png.is_file():
            map_img = cv2.imdecode(np.fromfile(str(fallback_png), dtype=np.uint8), cv2.IMREAD_COLOR)
    if map_img is None:
        map_img = np.zeros((256, 256, 3), dtype=np.uint8)

    terrain = TerrainMap.create_passable_default(
        region,
        cell_size_world=float(args.cell_size),
        default_terrain=TerrainType.FLAT_GRASS,
    )
    detector = CollectibleDetector.from_profiles_json(Path(args.profiles))
    vision = VisionPipeline(
        region_map=map_img,
        transform=MapCoordinateTransform(
            region_id=args.region,
            origin_px=(-float(region.bounds.min_x), -float(region.bounds.min_y)),
        ),
    )

    db_path = Path(args.db)
    if str(db_path) != ':memory:':
        db_path.parent.mkdir(parents=True, exist_ok=True)

    with NavDatabase(db_path) as db:
        rm = ResourceManager(db)
        learner = OpenWorldVideoLearner(
            resource_manager=rm,
            terrain_map=terrain,
            detector=detector,
            vision_pipeline=vision,
            config=VideoLearningConfig(
                region_id=args.region,
                sample_fps=float(args.sample_fps),
                target_materials=materials,
                merge_radius=float(args.merge_radius),
            ),
        )
        report = learner.learn_from_video(
            Path(args.video),
            export_json_path=Path(args.export_json) if args.export_json else None,
            terrain_json_path=Path(args.terrain_json) if args.terrain_json else None,
        )

    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(run_learn_from_video_cli())
