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


class RecoveryState(str, Enum):
    """定位失败递进恢复状态机状态（按代价从低到高逐级恢复）。"""

    NORMAL_TRACKING = 'NORMAL_TRACKING'
    SHORT_RESAMPLE = 'SHORT_RESAMPLE'
    FEATURE_RESYNC = 'FEATURE_RESYNC'
    MAP_CHECK_REQUESTED = 'MAP_CHECK_REQUESTED'
    CRITICAL_LOST = 'CRITICAL_LOST'


@dataclass(frozen=True)
class LocalizationDecision:
    """置信度评估与恢复状态机输出的结构化决策对象。"""

    confidence_level: ConfidenceLevel
    confidence_score: float
    recovery_state: RecoveryState
    should_halt_movement: bool                # 硬铁律：LOW/LOST 或非 NORMAL_TRACKING 恒为 True
    is_pose_trusted: bool                     # 硬铁律：LOST 或 CRITICAL_LOST 恒为 False
    recommended_action: str                   # CONTINUE | HALT_AND_RESAMPLE | TRIGGER_FEATURE_RESYNC | REQUEST_SINGLE_MAP_CHECK | ESCALATE_CRITICAL_LOST
    reason: str = ''
    timestamp_monotonic: float = 0.0


class ResourceStatus(str, Enum):
    """资源点生命周期状态。"""

    AVAILABLE = 'AVAILABLE'
    COLLECTED_COOLDOWN = 'COLLECTED_COOLDOWN'
    UNAVAILABLE = 'UNAVAILABLE'
    INVALID = 'INVALID'
    # 兼容既有状态成员
    DEPLETED = 'DEPLETED'
    UNREACHABLE = 'UNREACHABLE'
    UNKNOWN = 'UNKNOWN'

    @classmethod
    def normalize(cls, value: 'ResourceStatus | str') -> 'ResourceStatus':
        if isinstance(value, cls):
            return value
        key = str(value).strip().upper()
        if key in cls.__members__:
            return cls[key]
        raise ValueError(f'未知的 ResourceStatus: {value!r}')


class TaskState(str, Enum):
    """端到端动态采集任务 17 状态枚举（唯一权威契约定义，供 Task / Console / 日志共用）。"""

    IDLE = 'IDLE'
    PRECHECK_SAFETY = 'PRECHECK_SAFETY'
    LOCALIZING = 'LOCALIZING'
    EVALUATING_QUOTA = 'EVALUATING_QUOTA'
    PLANNING_TARGET = 'PLANNING_TARGET'
    PREPARING_TELEPORT = 'PREPARING_TELEPORT'
    EXECUTING_TELEPORT = 'EXECUTING_TELEPORT'
    NAVIGATING = 'NAVIGATING'
    RECOVERING_STUCK = 'RECOVERING_STUCK'
    RECOVERING_LOCALIZATION = 'RECOVERING_LOCALIZATION'
    REPLANNING = 'REPLANNING'
    APPROACHING_COLLECTIBLE = 'APPROACHING_COLLECTIBLE'
    VERIFYING_PRESENCE = 'VERIFYING_PRESENCE'
    INTERACTING_COLLECT = 'INTERACTING_COLLECT'
    CONFIRMING_COLLECTION = 'CONFIRMING_COLLECTION'
    COMPLETED = 'COMPLETED'
    ABORTED_SAFE = 'ABORTED_SAFE'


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
    """视觉定位输出：包含 4 级置信度与连续帧运动一致性标志。

    全局角度约定（与 core/vision/heading.py 严格一致）：
      - 图像坐标系（+x 向右/正东，+y 向下/正南）下，采用标准平面导航角：
        正东 (+x) = 0.0°，正北 (-y) = +90.0°，逆时针为正，归一化至 [-180.0, 180.0)。
    """

    coord: Optional[WorldCoord]
    heading_deg: Optional[float]
    confidence_level: ConfidenceLevel
    score: float = 0.0
    motion_consistent: bool = True
    source: str = 'minimap_template'
    timestamp_monotonic: float = 0.0
    reason: str = ''
    raw_match_score: float = 0.0
    affine_inlier_ratio: float = 0.0
    tracking_mode: str = 'idle'               # 'tracking' | 'resync' | 'rejected' | 'occluded' | 'lost'
    velocity_px_s: Tuple[float, float] = (0.0, 0.0)
    locate_ms: float = 0.0


@dataclass(frozen=True)
class MinimapPatch:
    """小地图预处理输出（供定位匹配与朝向估计共用）。"""

    center_norm: Tuple[float, float]          # 960x540 坐标系下的小地图圆心 (cx, cy)
    radius_px: int                            # 小地图外半径 R（裁剪尺寸为 2R x 2R）
    crop_bgr: np.ndarray                      # (2R, 2R, 3) uint8 BGR
    crop_gray: np.ndarray                     # (2R, 2R) uint8 灰度图
    terrain_mask: np.ndarray                  # (2R, 2R) uint8 二值掩膜：255=有效地形，0=UI边框/四角/中心图标
    ui_occluded_ratio: float                  # [0.0, 1.0] 被 UI/黑屏/弹窗遮挡比例
    is_occluded: bool = False                 # 是否触发遮挡告警
    preprocess_ms: float = 0.0


@dataclass(frozen=True)
class HeadingEstimate:
    """角色朝向角与连续帧角速度估计结果。

    角度约定：正东 (+x) = 0.0°，正北 (-y) = +90.0°，逆时针为正，范围 [-180.0, 180.0)。
    """

    heading_deg: Optional[float]
    heading_confidence: float                 # [0.0, 1.0]
    angular_velocity_dps: Optional[float] = None
    timestamp_monotonic: float = 0.0
    method: str = 'none'
    reason: str = ''


@dataclass(frozen=True)
class VisionFrameResult:
    """VisionPipeline 统一端到端输出契约（供 Planner / Movement / Task 消费）。"""

    frame_id: int
    timestamp_monotonic: float
    pose: PoseEstimate
    decision: LocalizationDecision
    minimap_patch: Optional[MinimapPatch]
    heading: Optional[HeadingEstimate] = None
    pipeline_ms: float = 0.0                  # 纯视觉流水线耗时（不含抓帧）
    total_latency_ms: float = 0.0             # 抓帧 + 视觉全链路总耗时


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
    status: ResourceStatus = ResourceStatus.AVAILABLE
    confidence: float = 1.0
    source: str = 'manual'
    last_verified_at: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    z: float = 0.0
    respawn_seconds: float = 86400.0
    last_collected_at: Optional[float] = None
    next_available_at: Optional[float] = None
    updated_at: float = 0.0

    @property
    def region_id(self) -> str:
        return self.coord.region_id

    @property
    def expected_yield(self) -> int:
        return int(self.est_qty)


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

    @property
    def utility_score(self) -> float:
        return float(self.score)

    @property
    def estimated_cost_sec(self) -> float:
        return float(self.est_travel_s) + float(self.est_collect_s)

    @property
    def suggested_teleport_id(self) -> Optional[str]:
        return self.via_teleport_id

    @property
    def selection_reason(self) -> str:
        return self.reason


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
    sprint: bool = False
    emergency_stop: bool = False
