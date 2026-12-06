"""独立视觉感知包（零 OK-script、零 pynput、零 PySide6 依赖）。"""
from core.contracts import HeadingEstimate, MinimapPatch, PoseEstimate, WorldCoord
from core.vision.camera_motion import (
    AffineMotionConfig,
    AffineMotionResult,
    MinimapMotionEstimator,
    decompose_partial_affine,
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
from core.vision.minimap_preprocess import MinimapConfig, MinimapPreprocessor

__all__ = [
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
]
