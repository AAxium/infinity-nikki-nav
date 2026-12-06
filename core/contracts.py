"""全局核心数据契约（纯数据结构，严禁依赖 ok-script、pynput 或 Win32 API）。

对齐 ARCHITECTURE.md 与 docs/p0/REFACTOR_PLAN.md：
  - FramePacket     : Input_Ctrl -> Vision
  - WorldCoord      : Mapping 全域共用坐标系对象
  - PoseEstimate    : Vision -> Movement / Planner / Task
  - RegionMap       : Mapping -> Vision / Planner
  - ResourceNode    : Resource -> Planner / Task
  - TargetCandidate : Planner(L1) -> Planner(L2)
  - PlannedPath     : Planner(L2) -> Movement / Task
  - ControlCommand  : Movement -> Input_Ctrl
  - TaskState       : Task -> Console / 日志
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# 统一内部视觉处理归一化尺寸（16:9）
NORM_WIDTH: int = 960
NORM_HEIGHT: int = 540


class ConfidenceLevel(str, Enum):
    """4 级定位置信度（严禁在 LOW/LOST 时伪造坐标或盲目移动）。"""

    HIGH = 'HIGH'
    MEDIUM = 'MEDIUM'
    LOW = 'LOW'
    LOST = 'LOST'


class ResourceStatus(str, Enum):
    """资源点生命周期状态。"""

    AVAILABLE = 'available'
    DEPLETED = 'depleted'
    UNREACHABLE = 'unreachable'
    UNKNOWN = 'unknown'


class TaskState(str, Enum):
    """动态采集任务引擎 17 状态机（10 主态 + 7 异常态）。"""

    # 主流程状态
    IDLE = 'IDLE'
    INITIALIZING = 'INITIALIZING'
    LOCALIZING = 'LOCALIZING'
    SELECTING_TARGET = 'SELECTING_TARGET'
    PLANNING_PATH = 'PLANNING_PATH'
    MOVING = 'MOVING'
    COLLECTING = 'COLLECTING'
    VERIFYING = 'VERIFYING'
    UPDATING_RESOURCES = 'UPDATING_RESOURCES'
    COMPLETED = 'COMPLETED'
    # 异常与恢复状态
    POSITION_LOST = 'POSITION_LOST'
    PATH_BLOCKED = 'PATH_BLOCKED'
    TARGET_UNAVAILABLE = 'TARGET_UNAVAILABLE'
    COLLECTION_FAILED = 'COLLECTION_FAILED'
    RECOVERING = 'RECOVERING'
    TASK_PAUSED = 'TASK_PAUSED'
    TASK_FAILED = 'TASK_FAILED'


@dataclass(frozen=True)
class FramePacket:
    """单帧游戏画面数据包（由 Input_Ctrl 产出并交付 Vision）。"""

    frame_id: int
    timestamp_monotonic: float
    raw_bgr: np.ndarray
    norm_bgr: np.ndarray
    raw_size: Tuple[int, int]                 # (width, height) 客户区物理像素
    client_rect: Tuple[int, int, int, int]    # (left, top, right, bottom) 屏幕坐标
    is_foreground: bool
    window_title: str = ''
    capture_ms: float = 0.0
    backend: str = 'win32_bitblt'


@dataclass(frozen=True)
class WorldCoord:
    """显式绑定区域与坐标空间的坐标对象，禁止跨坐标系隐式混算。"""

    region_id: str
    x: float
    y: float
    layer: int = 0
    coord_space: str = 'region_map'           # 'region_map' | 'world' | 'minimap'


@dataclass(frozen=True)
class PoseEstimate:
    """视觉定位输出：包含 4 级置信度与连续帧运动一致性标志。"""

    coord: Optional[WorldCoord]
    heading_deg: Optional[float]
    confidence_level: ConfidenceLevel
    score: float = 0.0
    motion_consistent: bool = True
    source: str = 'minimap_template'
    timestamp_monotonic: float = 0.0
    reason: str = ''


@dataclass
class RegionMap:
    """单区域地图元数据与可通行/障碍热区网格。"""

    region_id: str
    name: str
    image_path: str
    width: int
    height: int
    transform_matrix: Optional[List[List[float]]] = None
    calibration_rms_px: Optional[float] = None
    calibrated: bool = False
    walkable_grid: Optional[np.ndarray] = None
    hazard_grid: Optional[np.ndarray] = None
    teleports: Dict[str, WorldCoord] = field(default_factory=dict)


@dataclass
class ResourceNode:
    """独立于路线的地图资源点记录。"""

    node_id: str
    material_type: str
    coord: WorldCoord
    est_qty: int = 1
    status: ResourceStatus = ResourceStatus.UNKNOWN
    confidence: float = 0.0
    source: str = 'manual'
    last_verified_at: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TargetCandidate:
    """L1 目标选择器输出：包含收益、到达成本、地形风险与综合评分。"""

    node_id: str
    coord: WorldCoord
    material_type: str
    expected_yield: int
    est_travel_s: float
    est_collect_s: float
    terrain_risk: float
    score: float
    via_teleport_id: Optional[str] = None
    reason: str = ''


@dataclass(frozen=True)
class PlannedPath:
    """L2 路径规划器输出：动态生成的实际可行走航点序列。"""

    plan_id: str
    target_node_id: str
    waypoints: Tuple[WorldCoord, ...]
    total_cost: float
    turn_count: int = 0
    via_teleport_id: Optional[str] = None
    replan_reason: str = 'initial'
    created_at_monotonic: float = 0.0


@dataclass(frozen=True)
class ControlCommand:
    """Movement 控制器输出的受控执行指令（单步受 Safety 硬上限钳位）。"""

    move_vec: Tuple[float, float] = (0.0, 0.0)    # (side, front) 归一化方向
    yaw_delta_deg: float = 0.0
    jump: bool = False
    interact_key: Optional[str] = None
    max_duration_s: float = 0.25
    reason: str = ''
