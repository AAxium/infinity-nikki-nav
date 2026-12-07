"""无限暖暖独立视觉导航与动态资源采集系统核心包（零 OK-script 依赖）。"""
from core.contracts import (
    NORM_HEIGHT,
    NORM_WIDTH,
    ConfidenceLevel,
    ControlCommand,
    FramePacket,
    PlannedPath,
    PoseEstimate,
    RegionMap,
    ResourceNode,
    ResourceStatus,
    TargetCandidate,
    TaskState,
    WorldCoord,
)
from core.app import AppRuntimeConfig, AutonomousCollectorApp, snapshot_to_dict
from core.safety import SafetyGuard, VK_END, VK_F12

__all__ = [
    'NORM_WIDTH',
    'NORM_HEIGHT',
    'ConfidenceLevel',
    'ResourceStatus',
    'TaskState',
    'FramePacket',
    'WorldCoord',
    'PoseEstimate',
    'RegionMap',
    'ResourceNode',
    'TargetCandidate',
    'PlannedPath',
    'ControlCommand',
    'SafetyGuard',
    'VK_F12',
    'VK_END',
    'AppRuntimeConfig',
    'AutonomousCollectorApp',
    'snapshot_to_dict',
]
