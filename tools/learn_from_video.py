"""纯大世界视觉识别视频学习命令行工具（零 OK-script、零 PySide6、零 pynput 依赖）。

支持单视频、多集顺序批量学习与目录自动扫描：
  - 单集：python tools/learn_from_video.py --video videos/part1.mp4 --materials starlight_pursuit
  - 多集：python tools/learn_from_video.py --videos videos/up.mp4 videos/down.mp4 --materials starlight_pursuit
  - 目录：python tools/learn_from_video.py --video-dir videos --materials starlight_pursuit,stardust,starlight_crystal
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
    LocatorConfig,
    MapCoordinateTransform,
    MinimapConfig,
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VisionPipeline,
    discover_videos_in_dir,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='从 3D 大世界跑图录像（单集/多集/目录）自主学习资源点与可通行走廊（不依赖大地图标记）'
    )
    parser.add_argument('--video', type=str, default='', help='单个本地跑图视频路径 (.mp4/.mkv/.flv/.mov/.avi)')
    parser.add_argument(
        '--videos',
        nargs='+',
        default=[],
        help='多个本地跑图视频路径（按顺序连续学习并跨视频去重）',
    )
    parser.add_argument(
        '--video-dir',
        type=str,
        default='',
        help='视频目录路径（自动扫描目录下按文件名排序的全部视频文件）',
    )
    parser.add_argument(
        '--materials',
        type=str,
        default='starlight_pursuit,stardust,starlight_crystal',
        help='逗号分隔的目标材料类型，默认 starlight_pursuit,stardust,starlight_crystal',
    )
    parser.add_argument('--region', type=str, default='wishfield', help='默认主区域 ID，默认 wishfield')
    parser.add_argument(
        '--regions',
        type=str,
        default='',
        help='逗号分隔的多区域候选列表（如 miraland,firework_isles,star_sea），启用跨区域自动切换',
    )
    parser.add_argument(
        '--maps-root',
        type=str,
        default='maps',
        help='多区域底图根目录（配合 --regions 使用，默认 maps）',
    )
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
    parser.add_argument('--sample-fps', type=float, default=2.0, help='视频抽帧帧率，默认 2.0 FPS')
    parser.add_argument('--lost-resync-interval', type=int, default=5, help='连续 LOST 时跨区重同步节流间隔帧数，默认 5')
    parser.add_argument('--merge-radius', type=float, default=4.0, help='空间聚类去重半径，默认 4.0')
    parser.add_argument('--cell-size', type=float, default=10.0, help='地形网格分辨率，默认 10.0')
    return parser


def _resolve_video_inputs(args: argparse.Namespace) -> List[Path]:
    paths: List[Path] = []
    if args.video:
        paths.append(Path(args.video))
    for item in args.videos or []:
        if item:
            paths.append(Path(item))
    if args.video_dir:
        paths.extend(discover_videos_in_dir(Path(args.video_dir)))
    # 保序去重
    unique: List[Path] = []
    seen = set()
    for p in paths:
        key = str(p.resolve()) if p.exists() else str(p)
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def run_learn_from_video_cli(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    video_paths = _resolve_video_inputs(args)
    if not video_paths:
        if args.video_dir:
            print(
                json.dumps(
                    {
                        'status': 'no_videos_found',
                        'message': f'目录 {args.video_dir!r} 中暂无可学习的视频文件，已安全退出。',
                        'video_count': 0,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        parser.error('请通过 --video、--videos 或 --video-dir 指定至少一个视频源')

    materials = tuple(m.strip() for m in args.materials.split(',') if m.strip())
    detector = CollectibleDetector.from_profiles_json(Path(args.profiles))
    mm_cfg = MinimapConfig(center_norm=(90.1, 82.0), radius_px=51, auto_detect_circle=True)
    loc_cfg = LocatorConfig(
        multiscale_enabled=True,
        multiscale_factors=(0.14, 0.16, 0.20, 0.26, 0.34, 0.48, 0.70, 1.0),
        min_multiscale_tpl_px=14,
    )

    def _load_single_region(rid: str, rdir: Path):
        mpath = rdir / '_manifest.json'
        if not mpath.is_file():
            raise FileNotFoundError(f'缺少底图清单文件: {mpath}')
        reg = RegionRegistry.from_legacy_manifest(mpath, region_id=rid)
        mimg = None
        if reg.base_map_path and Path(reg.base_map_path).is_file():
            mimg = cv2.imdecode(np.fromfile(reg.base_map_path, dtype=np.uint8), cv2.IMREAD_COLOR)
        if mimg is None and (rdir / '_map-frame.png').is_file():
            mimg = cv2.imdecode(np.fromfile(str(rdir / '_map-frame.png'), dtype=np.uint8), cv2.IMREAD_COLOR)
        if mimg is None:
            mimg = np.zeros((256, 256, 3), dtype=np.uint8)
        tmap = TerrainMap.create_passable_default(
            reg, cell_size_world=float(args.cell_size), default_terrain=TerrainType.FLAT_GRASS
        )
        vp = VisionPipeline(
            region_map=mimg,
            transform=MapCoordinateTransform(
                region_id=rid,
                origin_px=(-float(reg.bounds.min_x), -float(reg.bounds.min_y)),
            ),
            minimap_config=mm_cfg,
            locator_config=loc_cfg,
        )
        return tmap, vp

    region_pipelines = {}
    region_terrains = {}
    if args.regions:
        maps_root = Path(args.maps_root)
        for rid in (r.strip() for r in args.regions.split(',') if r.strip()):
            rdir = maps_root / rid
            if (rdir / '_manifest.json').is_file():
                tmap, vp = _load_single_region(rid, rdir)
                region_terrains[rid] = tmap
                region_pipelines[rid] = vp
        if not region_pipelines:
            raise FileNotFoundError(f'在 {maps_root} 下未找到任何有效区域底图: {args.regions}')
        primary_rid = next(iter(region_pipelines.keys()))
        terrain = region_terrains[primary_rid]
        vision = region_pipelines[primary_rid]
    else:
        primary_rid = args.region
        terrain, vision = _load_single_region(primary_rid, Path(args.map_dir))
        region_terrains[primary_rid] = terrain
        region_pipelines[primary_rid] = vision

    db_path = Path(args.db)
    if str(db_path) != ':memory:':
        db_path.parent.mkdir(parents=True, exist_ok=True)

    export_json = Path(args.export_json) if args.export_json else None
    terrain_json = Path(args.terrain_json) if args.terrain_json else None

    def _stderr_progress(info: dict) -> None:
        vname = Path(str(info.get('video_source', ''))).name
        print(
            f"[learn_from_video] {vname} {info['percent']}% "
            f"({info['sampled_frames']}/{info['expected_sampled_frames']}) "
            f"elapsed={info['elapsed_sec']:.1f}s "
            f"loc={info['localization_ratio']*100:.1f}% "
            f"contact_pickups={info['contact_pickups_confirmed']}",
            file=sys.stderr,
            flush=True,
        )

    with NavDatabase(db_path) as db:
        rm = ResourceManager(db)
        learner = OpenWorldVideoLearner(
            resource_manager=rm,
            terrain_map=terrain,
            detector=detector,
            vision_pipeline=vision,
            region_pipelines=region_pipelines,
            region_terrains=region_terrains,
            config=VideoLearningConfig(
                region_id=primary_rid,
                sample_fps=float(args.sample_fps),
                target_materials=materials,
                merge_radius=float(args.merge_radius),
                lost_resync_interval=max(1, int(args.lost_resync_interval)),
            ),
        )
        if len(video_paths) == 1 and not args.videos and not args.video_dir:
            report = learner.learn_from_video(
                video_paths[0],
                export_json_path=export_json,
                terrain_json_path=terrain_json,
                progress_callback=_stderr_progress,
            )
        else:
            report = learner.learn_from_videos(
                video_paths,
                export_json_path=export_json,
                terrain_json_path=terrain_json,
                progress_callback=_stderr_progress,
            )

    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(run_learn_from_video_cli())
