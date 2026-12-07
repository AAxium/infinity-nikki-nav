"""独立闭环移动控制子系统（零 OK-script、零 pynput 依赖）。

模块：
  - pid.py      : 航向 PID 控制器（角度环绕、微分先行、抗积分饱和、死区抑制）
  - follower.py : 实时视觉闭环路径跟随器（航点推进、横向偏航 CTE、弯道减速与低置信度停车）
"""
from core.movement.follower import (
    FollowStepResult,
    FollowerConfig,
    PathFollower,
)
from core.movement.pid import (
    HeadingPIDController,
    PIDConfig,
    bearing_to_target_deg,
    normalize_angle_deg,
    shortest_angular_error_deg,
)

__all__ = [
    'PIDConfig',
    'normalize_angle_deg',
    'shortest_angular_error_deg',
    'bearing_to_target_deg',
    'HeadingPIDController',
    'FollowerConfig',
    'FollowStepResult',
    'PathFollower',
]
