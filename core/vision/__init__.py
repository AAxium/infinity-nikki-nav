"""独立视觉感知包（零 OK-script、零 pynput、零 PySide6 依赖）。"""
from core.contracts import (
    ConfidenceLevel,
    HeadingEstimate,
    LocalizationDecision,
    MinimapPatch,
    PoseEstimate,
    RecoveryState,
    VisionFrameResult,
    WorldCoord,
)
from core.vision.pipeline import VisionPipeline
from core.vision.camera_motion import (
    AffineMotionConfig,
    AffineMotionResult,
    MinimapMotionEstimator,
    decompose_partial_affine,
)
from core.vision.confidence import (
    ACTION_CONTINUE,
    ACTION_ESCALATE_CRITICAL_LOST,
    ACTION_HALT_AND_RESAMPLE,
    ACTION_REQUEST_SINGLE_MAP_CHECK,
    ACTION_TRIGGER_FEATURE_RESYNC,
    ConfidenceConfig,
    ConfidenceEvaluator,
    LocalizationRecoveryFSM,
    RecoveryConfig,
)
from core.vision.heading import (
    HeadingConfig,
    HeadingEstimator,
    angular_diff_deg,
    vector_to_heading_deg,
    wrap_angle_deg,
)
from core.vision.minimap_locator import (
    LocatorConfig,
    MapCoordinateTransform,
    MinimapLocator,
)
from core.vision.collectible_detector import (
    DEFAULT_MATERIAL_PROFILES,
    CollectibleDetection,
    CollectibleDetector,
    CollectibleDetectorConfig,
    MaterialVisualProfile,
    PickupEventSignal,
    PickupEventTracker,
    load_profiles_from_json,
)
from core.vision.video_learner import (
    OpenWorldVideoLearner,
    VideoLearningConfig,
    VideoLearningReport,
)
from core.vision.minimap_preprocess import MinimapConfig, MinimapPreprocessor

__all__ = [
    'ConfidenceLevel',
    'RecoveryState',
    'LocalizationDecision',
    'MinimapPatch',
    'MinimapConfig',
    'MinimapPreprocessor',
    'HeadingEstimate',
    'HeadingConfig',
    'HeadingEstimator',
    'wrap_angle_deg',
    'angular_diff_deg',
    'vector_to_heading_deg',
    'AffineMotionConfig',
    'AffineMotionResult',
    'MinimapMotionEstimator',
    'decompose_partial_affine',
    'MapCoordinateTransform',
    'LocatorConfig',
    'MinimapLocator',
    'PoseEstimate',
    'WorldCoord',
    'ConfidenceConfig',
    'ConfidenceEvaluator',
    'RecoveryConfig',
    'LocalizationRecoveryFSM',
    'ACTION_CONTINUE',
    'ACTION_HALT_AND_RESAMPLE',
    'ACTION_TRIGGER_FEATURE_RESYNC',
    'ACTION_REQUEST_SINGLE_MAP_CHECK',
    'ACTION_ESCALATE_CRITICAL_LOST',
    'VisionFrameResult',
    'VisionPipeline',
    'MaterialVisualProfile',
    'DEFAULT_MATERIAL_PROFILES',
    'CollectibleDetectorConfig',
    'CollectibleDetection',
    'CollectibleDetector',
    'load_profiles_from_json',
    'PickupEventSignal',
    'PickupEventTracker',
    'VideoLearningConfig',
    'VideoLearningReport',
    'OpenWorldVideoLearner',
]
