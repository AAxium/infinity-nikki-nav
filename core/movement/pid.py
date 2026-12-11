"""PID 航向纠偏控制器（带角度环绕、抗积分饱和与微分先行，零 OK-script 依赖）。

全局角度与坐标系方向约定（与 core/vision/heading.py、core/mapping/coords.py 严格对齐）：
  - WorldCoord 平面轴向：+x 向东（右），+y 向南（下），-y 向北（上）。
  - 角色朝向角 heading_deg ∈ [-180.0, 180.0)：
      * 正东 (+x) = 0.0°，正北 (-y) = +90.0°，正西 (-x) = -180.0°，正南 (+y) = -90.0°。
      * 逆时针（左转）为正，顺时针（右转）为负。
  - 从当前位置 (x, y) 指向目标航点 (tx, ty) 的期望方位角公式：
      target_heading_deg = normalize_angle_deg(degrees(atan2(-(ty - y), tx - x)))
  - 最短角误差：
      error_deg = shortest_angular_error_deg(target_heading_deg, current_heading_deg)
      * error_deg > 0 表示目标在左侧（逆时针方向），PID 输出正值使 heading_deg 增大；
      * error_deg < 0 表示目标在右侧（顺时针方向），PID 输出负值使 heading_deg 减小。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Dict, Optional


def normalize_angle_deg(angle: float) -> float:
    """将任意角度归一化至 [-180.0, 180.0) 区间。"""
    wrapped = (float(angle) + 180.0) % 360.0 - 180.0
    if wrapped >= 180.0:
        wrapped -= 360.0
    return wrapped


def shortest_angular_error_deg(target_deg: float, current_deg: float) -> float:
    """计算 target_deg - current_deg 的最短有符号角差，范围 [-180.0, 180.0)。

    示例：
      - shortest_angular_error_deg(+179.0, -179.0) == -2.0（顺时针转 2°）
      - shortest_angular_error_deg(-179.0, +179.0) == +2.0（逆时针转 2°）
    """
    return normalize_angle_deg(float(target_deg) - float(current_deg))


def bearing_to_target_deg(
    curr_x: float,
    curr_y: float,
    target_x: float,
    target_y: float,
) -> float:
    """由 WorldCoord (+x 东, +y 南) 计算指向目标点的标准平面导航角 [-180.0, 180.0)。"""
    dx = float(target_x) - float(curr_x)
    dy = float(target_y) - float(curr_y)
    return normalize_angle_deg(math.degrees(math.atan2(-dy, dx)))


@dataclass(frozen=True)
class PIDConfig:
    """航向 PID 控制器参数。"""

    kp: float = 0.85
    ki: float = 0.08
    kd: float = 0.12
    integral_limit: float = 30.0
    deadband_deg: float = 2.0
    max_output_deg: float = 35.0
    derivative_filter_alpha: float = 0.35
    max_slew_rate_deg_per_step: float = 0.0
    max_steer_dx: float = 0.0
    pixels_per_deg: float = 6.0

    def __post_init__(self) -> None:
        if self.kp < 0.0 or self.ki < 0.0 or self.kd < 0.0:
            raise ValueError('PID 增益 kp/ki/kd 不能为负')
        if self.integral_limit < 0.0:
            raise ValueError(f'integral_limit 不能为负: {self.integral_limit}')
        if self.deadband_deg < 0.0:
            raise ValueError(f'deadband_deg 不能为负: {self.deadband_deg}')
        if self.max_output_deg <= 0.0:
            raise ValueError(f'max_output_deg 必须大于 0: {self.max_output_deg}')
        if not (0.0 < self.derivative_filter_alpha <= 1.0):
            raise ValueError(
                f'derivative_filter_alpha 必须在 (0.0, 1.0] 范围内: {self.derivative_filter_alpha}'
            )
        if self.max_slew_rate_deg_per_step < 0.0:
            raise ValueError(f'max_slew_rate_deg_per_step 不能为负: {self.max_slew_rate_deg_per_step}')
        if self.max_steer_dx < 0.0:
            raise ValueError(f'max_steer_dx 不能为负: {self.max_steer_dx}')
        if self.pixels_per_deg <= 0.0:
            raise ValueError(f'pixels_per_deg 必须大于 0: {self.pixels_per_deg}')


def load_pid_damping_params(path: Path = Path('configs/v34_nav_params.json')) -> Dict[str, Any]:
    """从 v34_nav_params.json 读取 pid_damping_and_recovery 参数（缺失时返回安全默认值）。"""
    defaults: Dict[str, Any] = {
        'heading_deadzone_deg': 6.0,
        'max_steer_dx': 90.0,
        'pixels_per_deg': 6.0,
        'max_slew_rate_deg_per_step': 12.0,
        'turn_in_place_threshold_deg': 55.0,
        'stuck_window_sec': 2.5,
        'stuck_min_displacement_world': 2.0,
        'tier1_jump_observe_sec': 1.5,
        'tier2_backoff_sec': 0.35,
        'tier2_strafe_sec': 0.60,
        'tier3_target_cooldown_sec': 180.0,
    }
    try:
        p = Path(path)
        if p.is_file():
            raw = json.loads(p.read_text(encoding='utf-8'))
            sec = raw.get('pid_damping_and_recovery')
            if isinstance(sec, dict):
                for k in defaults:
                    if k in sec and sec[k] is not None:
                        defaults[k] = float(sec[k])
    except Exception:
        pass
    return defaults


class HeadingPIDController:
    """带微分先行（Derivative-on-Measurement）与抗积分饱和的航向 PID 控制器。"""

    def __init__(self, config: Optional[PIDConfig] = None) -> None:
        self._config: PIDConfig = config or PIDConfig()
        self._integral: float = 0.0
        self._prev_measurement_deg: Optional[float] = None
        self._filtered_deriv_dps: float = 0.0
        self._prev_output_deg: float = 0.0

    @property
    def config(self) -> PIDConfig:
        return self._config

    @property
    def integral(self) -> float:
        return self._integral

    def reset(self) -> None:
        """切换新航点、停车或恢复跟踪时清空积分与历史测量值。"""
        self._integral = 0.0
        self._prev_measurement_deg = None
        self._filtered_deriv_dps = 0.0
        self._prev_output_deg = 0.0

    def update(
        self,
        target_heading_deg: float,
        current_heading_deg: float,
        dt_sec: float,
    ) -> float:
        """计算单步航向纠偏输出（度），正值表示逆时针左转，负值表示顺时针右转。"""
        dt = float(dt_sec)
        if not math.isfinite(dt) or dt <= 0.0:
            return 0.0

        cfg = self._config
        curr_norm = normalize_angle_deg(current_heading_deg)
        error = shortest_angular_error_deg(target_heading_deg, curr_norm)

        # 微分先行：仅对测量值求导，避免切换目标航点瞬间产生微分冲击（Derivative Kick）
        if self._prev_measurement_deg is not None:
            raw_d_meas = shortest_angular_error_deg(curr_norm, self._prev_measurement_deg) / dt
            alpha = cfg.derivative_filter_alpha
            self._filtered_deriv_dps = alpha * raw_d_meas + (1.0 - alpha) * self._filtered_deriv_dps
        else:
            self._filtered_deriv_dps = 0.0
        self._prev_measurement_deg = curr_norm

        # 死区抑制：直线行进微小噪声直接输出 0，同时缓慢泄放积分防止残留拖尾
        if abs(error) < cfg.deadband_deg:
            self._integral *= 0.5
            if abs(self._integral) < 1e-4:
                self._integral = 0.0
            self._prev_output_deg = 0.0
            return 0.0

        # 抗积分饱和（钳位在 [-integral_limit, +integral_limit]）
        self._integral += error * dt
        if cfg.integral_limit > 0.0:
            self._integral = max(-cfg.integral_limit, min(cfg.integral_limit, self._integral))
        else:
            self._integral = 0.0

        p_term = cfg.kp * error
        i_term = cfg.ki * self._integral
        d_term = -cfg.kd * self._filtered_deriv_dps
        raw_output = p_term + i_term + d_term

        # 单步最大转向角度 / 像素限幅
        eff_max_deg = float(cfg.max_output_deg)
        if cfg.max_steer_dx > 0.0:
            eff_max_deg = min(eff_max_deg, float(cfg.max_steer_dx) / float(cfg.pixels_per_deg))
        clamped = max(-eff_max_deg, min(eff_max_deg, raw_output))

        # 转向变化率限幅（slew-rate limit），防止单步突跳引起左右画龙振荡
        if cfg.max_slew_rate_deg_per_step > 0.0:
            delta = clamped - self._prev_output_deg
            max_delta = float(cfg.max_slew_rate_deg_per_step)
            if delta > max_delta:
                clamped = self._prev_output_deg + max_delta
            elif delta < -max_delta:
                clamped = self._prev_output_deg - max_delta

        self._prev_output_deg = clamped
        return clamped
