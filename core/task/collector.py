"""采集交互与结果确认执行器（零 OK-script、零 pynput 依赖）。

状态闭环：
  1. 前置安全门控（急停 / 失焦 / 低置信度立即释放全键并返回 HALTED_BY_SAFETY）
  2. 多帧存在性核验：连续 presence_check_frames 帧无目标且无提示 -> mark_unavailable(VISUAL_DEPLETED)
  3. 静止单次 F 键交互（带冷却防连按）-> 核验独立拾取反馈 -> mark_collected + 流水落库
  4. 达到 max_interact_attempts 仍未确认 -> mark_unavailable(INTERACTION_TIMEOUT) 避免死循环
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import time
from typing import Dict, Optional, Tuple

import numpy as np

from core.contracts import ControlCommand
from core.input_ctrl.keyboard import SafeInputExecutor
from core.resource.manager import ResourceManager
from core.storage.db import NavDatabase
from core.vision.collectible_detector import (
    CollectibleDetection,
    CollectibleDetector,
    ContactPickupTracker,
)


def load_interaction_modes_from_json(json_path: str | Path) -> Dict[str, str]:
    """从 collectible_profiles.json 读取各材料的交互模式（'contact' | 'key'）。"""
    path = Path(json_path)
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding='utf-8'))
    profiles = raw.get('profiles', {}) if isinstance(raw, dict) else {}
    modes: Dict[str, str] = {}
    if isinstance(profiles, dict):
        for mat, spec in profiles.items():
            if isinstance(spec, dict):
                modes[str(mat)] = str(spec.get('interaction_mode', 'key')).strip().lower()
    return modes


class CollectionOutcomeStatus(str, Enum):
    """单次采集交互确认结果状态。"""

    SUCCESS = 'SUCCESS'
    UNAVAILABLE_DEPLETED = 'UNAVAILABLE_DEPLETED'
    INTERACTION_RETRYING = 'INTERACTION_RETRYING'
    INTERACTION_TIMEOUT = 'INTERACTION_TIMEOUT'
    HALTED_BY_SAFETY = 'HALTED_BY_SAFETY'


@dataclass(frozen=True)
class CollectorConfig:
    """采集交互与结果确认参数配置。"""

    interact_key: str = 'F'
    presence_check_frames: int = 2
    max_interact_attempts: int = 3
    interact_cooldown_sec: float = 0.6
    unavailable_retry_after_sec: float = 300.0
    contact_materials: Tuple[str, ...] = ('starlight_pursuit',)
    contact_confirm_distance_world: float = 3.5
    assist_contact_timeout_sec: float = 12.0
    simulated_pickups: bool = False

    def __post_init__(self) -> None:
        if int(self.presence_check_frames) <= 0:
            raise ValueError(f'presence_check_frames 必须大于 0: {self.presence_check_frames}')
        if int(self.max_interact_attempts) <= 0:
            raise ValueError(f'max_interact_attempts 必须大于 0: {self.max_interact_attempts}')
        if float(self.interact_cooldown_sec) < 0.0:
            raise ValueError(f'interact_cooldown_sec 不能为负: {self.interact_cooldown_sec}')
        if float(self.assist_contact_timeout_sec) <= 0.0:
            raise ValueError(f'assist_contact_timeout_sec 必须大于 0: {self.assist_contact_timeout_sec}')


@dataclass(frozen=True)
class CollectionStepResult:
    """单步采集交互执行输出契约。"""

    status: CollectionOutcomeStatus
    node_id: str
    material_type: str
    attempt_count: int
    actual_yield: int
    detection: Optional[CollectibleDetection]
    message: str = ''


class CollectionInteractor:
    """到达资源点后的视觉核验、受控 F 键交互与数据库回写闭环执行器。"""

    def __init__(
        self,
        detector: CollectibleDetector,
        executor: SafeInputExecutor,
        resource_manager: ResourceManager,
        db: Optional[NavDatabase] = None,
        config: Optional[CollectorConfig] = None,
    ) -> None:
        self._detector: CollectibleDetector = detector
        self._executor: SafeInputExecutor = executor
        self._resource_manager: ResourceManager = resource_manager
        self._db: Optional[NavDatabase] = db or resource_manager.db
        self._config: CollectorConfig = config or CollectorConfig()

        self._active_node_id: Optional[str] = None
        self._absent_frames: int = 0
        self._attempt_count: int = 0
        self._last_interact_ts: float = -1e9
        self._contact_tracker: ContactPickupTracker = ContactPickupTracker(
            min_approach_frames=1,
            confirm_absent_frames=1,
        )
        self._contact_seen_frames: int = 0
        self._contact_first_seen_ts: Optional[float] = None
        self._contact_view = None
        self._receipt_frames = 0
        self._awaiting_receipt = False

    @property
    def contact_visible(self) -> bool:
        return self._contact_seen_frames > 0

    @property
    def config(self) -> CollectorConfig:
        return self._config

    def reset(self) -> None:
        self._active_node_id = None
        self._absent_frames = 0
        self._attempt_count = 0
        self._last_interact_ts = -1e9
        self._contact_tracker.reset()
        self._contact_seen_frames = 0
        self._contact_first_seen_ts = None
        self._contact_view = None
        self._receipt_frames = 0
        self._awaiting_receipt = False

    def _safe_mark_collected(self, node_id: str, actual_yield: int, now_ts: float) -> None:
        if self._resource_manager.get_node(node_id) is not None:
            self._resource_manager.mark_collected(
                node_id=node_id,
                actual_yield=int(actual_yield),
                now_ts=float(now_ts),
                notes='confirmed_pickup',
            )

    def _safe_mark_unavailable(self, node_id: str, reason: str, now_ts: float) -> None:
        if self._resource_manager.get_node(node_id) is not None:
            self._resource_manager.mark_unavailable(
                node_id=node_id,
                reason=reason,
                now_ts=float(now_ts),
                retry_after_sec=self._config.unavailable_retry_after_sec,
            )

    def step(
        self,
        node_id: str,
        material_type: str,
        frame_bgr: np.ndarray,
        *,
        expected_yield: int = 1,
        is_foreground: bool = True,
        should_halt_movement: bool = False,
        now_ts: Optional[float] = None,
        pickup_feedback_detected: bool = False,
        interaction_mode: Optional[str] = None,
        distance_to_target: Optional[float] = None,
        assist_mode: bool = False,
    ) -> CollectionStepResult:
        """执行单帧采集核验、受控交互或结果确认，并自动回写资源数据库。"""
        ts = float(time.time() if now_ts is None else now_ts)

        # 1. 前置安全门控（急停 / 失焦 / 低置信度立即释放全键并阻断交互；纯只读领航模式下零键鼠调用）
        if assist_mode:
            if self._executor.safety_guard.poll_once() or self._executor.safety_guard.is_stopped:
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.HALTED_BY_SAFETY,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=0,
                    actual_yield=0,
                    detection=None,
                    message='safety_blocked:estop',
                )
        else:
            allowed, guard_reason = self._executor.enforce_guard(
                is_foreground=is_foreground,
                should_halt_movement=should_halt_movement,
            )
            if not allowed:
                self._contact_tracker.reset()
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.HALTED_BY_SAFETY,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=self._attempt_count,
                    actual_yield=0,
                    detection=None,
                    message=f'safety_blocked:{guard_reason}',
                )

        # 切换新点位时重置会话状态
        if self._active_node_id != node_id:
            self.reset()
            self._active_node_id = node_id

        # 1.5 先判定交互模式：按键模式需静止交互并先释放移动键；触碰模式在靠近吸收完成前严禁提前松键；
        # assist_mode 下禁止任何键鼠调用
        mode = (
            'contact'
            if assist_mode
            else (
                str(interaction_mode).strip().lower()
                if interaction_mode is not None
                else ('contact' if material_type in self._config.contact_materials else 'key')
            )
        )
        if not assist_mode and mode != 'contact':
            self._executor.keyboard.release_all()

        det = self._detector.detect(frame_bgr, target_material=material_type)
        if mode != 'contact':
            if det.reason in ('black_screen', 'overexposed_screen'):
                self.reset()
                return CollectionStepResult(
                    CollectionOutcomeStatus.HALTED_BY_SAFETY, node_id, material_type, 0, 0, det,
                    'invalid_collection_frame',
                )
            # 提示框自身也能使 detected 为真。物品轮廓和交互提示必须同时存在。
            ready = det.prompt_visible and det.bbox_norm is not None and det.material_type == material_type
            receipt = self._detector.receipts.get(material_type)
            visible = receipt is not None and receipt.matches(frame_bgr)
            if not self._attempt_count and (visible or pickup_feedback_detected):
                # 进入点位时已有旧提示，等它退场，不能把目标登记为空点。
                self._absent_frames = 0
                return CollectionStepResult(
                    CollectionOutcomeStatus.INTERACTION_RETRYING, node_id, material_type,
                    0, 0, det, 'waiting_old_receipt',
                )
            if self._attempt_count:
                self._receipt_frames = self._receipt_frames + 1 if visible else 0
        if mode == 'contact':
            nearby = distance_to_target is None or distance_to_target <= self._config.contact_confirm_distance_world
            valid = nearby and det.reason not in ('black_screen', 'overexposed_screen')
            # 镜头大幅转动、加载或失焦时，画面中消失的光球不能算拾取。
            view = frame_bgr[::12, ::12].astype(np.int16)
            previous = self._contact_view
            if not valid or (
                previous is not None
                and (view.shape != previous.shape or np.mean(np.abs(view - previous)) > 16)
            ):
                self._contact_tracker.reset()
            self._contact_view = view if valid else None
            signal = valid and self._contact_tracker.update(det, target_materials={material_type}).triggered
            if (valid and pickup_feedback_detected and self._contact_seen_frames) or (signal and not det.detected):
                if not assist_mode:
                    self._executor.keyboard.release_all()
                self._safe_mark_collected(node_id, actual_yield=expected_yield, now_ts=ts)
                self.reset()
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.SUCCESS,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=0,
                    actual_yield=int(expected_yield),
                    detection=det,
                    message='contact_pickup_confirmed',
                )
            if det.detected:
                if self._contact_first_seen_ts is None:
                    self._contact_first_seen_ts = ts
                self._contact_seen_frames += 1
                if assist_mode:
                    contact_timed_out = (ts - self._contact_first_seen_ts) >= float(
                        self._config.assist_contact_timeout_sec
                    )
                else:
                    contact_timed_out = self._contact_seen_frames >= max(
                        12, self._config.presence_check_frames * 4
                    )
                if contact_timed_out:
                    if not assist_mode:
                        self._executor.keyboard.release_all()
                    self._safe_mark_unavailable(node_id, reason='CONTACT_UNCONFIRMED', now_ts=ts)
                    self.reset()
                    return CollectionStepResult(
                        CollectionOutcomeStatus.INTERACTION_TIMEOUT, node_id, material_type, 0, 0, det,
                        'contact_still_visible',
                    )
                self._absent_frames = 0
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.INTERACTION_RETRYING,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=0,
                    actual_yield=0,
                    detection=det,
                    message='contact_approaching',
                )
            self._absent_frames += 1
            if self._absent_frames >= self._config.presence_check_frames:
                if not assist_mode:
                    self._executor.keyboard.release_all()
                self._safe_mark_unavailable(node_id, reason='VISUAL_DEPLETED', now_ts=ts)
                self.reset()
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.UNAVAILABLE_DEPLETED,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=0,
                    actual_yield=0,
                    detection=det,
                    message='contact_target_absent',
                )
            return CollectionStepResult(
                status=CollectionOutcomeStatus.INTERACTION_RETRYING,
                node_id=node_id,
                material_type=material_type,
                attempt_count=0,
                actual_yield=0,
                detection=det,
                message='contact_verifying_presence',
            )

        # 2. 已触发过交互 -> 确认结果或冷却后重试/超时放弃
        if self._attempt_count > 0:
            simulated = self._config.simulated_pickups and det.reason == 'not_found'
            if pickup_feedback_detected or simulated or self._receipt_frames >= 2:
                quantity = receipt.quantity if self._receipt_frames >= 2 else int(expected_yield)
                attempts = self._attempt_count
                self._safe_mark_collected(node_id, actual_yield=quantity, now_ts=ts)
                self.reset()
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.SUCCESS,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=attempts,
                    actual_yield=quantity,
                    detection=det,
                    message='pickup_confirmed',
                )

            # 提示一旦消失，即使重现也不再重试，防止误点下一目标。
            if not ready or visible:
                self._awaiting_receipt = True
            if self._awaiting_receipt:
                if ts - self._last_interact_ts < 2.0:
                    return CollectionStepResult(
                        CollectionOutcomeStatus.INTERACTION_RETRYING, node_id, material_type,
                        self._attempt_count, 0, det, 'waiting_pickup_receipt',
                    )
                attempts = self._attempt_count
                self._safe_mark_unavailable(node_id, reason='PICKUP_UNCONFIRMED', now_ts=ts)
                self.reset()
                return CollectionStepResult(
                    CollectionOutcomeStatus.INTERACTION_TIMEOUT, node_id, material_type,
                    attempts, 0, det, 'pickup_unconfirmed',
                )

            if (ts - self._last_interact_ts) < self._config.interact_cooldown_sec:
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.INTERACTION_RETRYING,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=self._attempt_count,
                    actual_yield=0,
                    detection=det,
                    message='waiting_interact_cooldown',
                )

            if self._attempt_count >= self._config.max_interact_attempts:
                attempts = self._attempt_count
                self._safe_mark_unavailable(node_id, reason='INTERACTION_TIMEOUT', now_ts=ts)
                self.reset()
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.INTERACTION_TIMEOUT,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=attempts,
                    actual_yield=0,
                    detection=det,
                    message='max_interact_attempts_exceeded',
                )

            ok, exec_reason = self._executor.execute_command(
                ControlCommand(interact_key=self._config.interact_key, reason='collect_retry'),
                is_foreground=is_foreground,
                should_halt_movement=False,
            )
            if not ok:
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.HALTED_BY_SAFETY,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=self._attempt_count,
                    actual_yield=0,
                    detection=det,
                    message=f'safety_blocked:{exec_reason}',
                )
            self._attempt_count += 1
            self._last_interact_ts = ts
            return CollectionStepResult(
                status=CollectionOutcomeStatus.INTERACTION_RETRYING,
                node_id=node_id,
                material_type=material_type,
                attempt_count=self._attempt_count,
                actual_yield=0,
                detection=det,
                message=f'interact_retry_{self._attempt_count}',
            )

        # 3. 尚未交互 -> 存在性核验
        if ready:
            self._absent_frames = 0
            ok, exec_reason = self._executor.execute_command(
                ControlCommand(interact_key=self._config.interact_key, reason='collect_interact'),
                is_foreground=is_foreground,
                should_halt_movement=False,
            )
            if not ok:
                return CollectionStepResult(
                    status=CollectionOutcomeStatus.HALTED_BY_SAFETY,
                    node_id=node_id,
                    material_type=material_type,
                    attempt_count=0,
                    actual_yield=0,
                    detection=det,
                    message=f'safety_blocked:{exec_reason}',
                )
            self._attempt_count = 1
            self._last_interact_ts = ts
            return CollectionStepResult(
                status=CollectionOutcomeStatus.INTERACTION_RETRYING,
                node_id=node_id,
                material_type=material_type,
                attempt_count=1,
                actual_yield=0,
                detection=det,
                message='interact_dispatched',
            )

        self._absent_frames += 1
        if self._absent_frames >= self._config.presence_check_frames:
            self._safe_mark_unavailable(node_id, reason='VISUAL_DEPLETED', now_ts=ts)
            self.reset()
            return CollectionStepResult(
                status=CollectionOutcomeStatus.UNAVAILABLE_DEPLETED,
                node_id=node_id,
                material_type=material_type,
                attempt_count=0,
                actual_yield=0,
                detection=det,
                message='visual_depleted_confirmed',
            )

        return CollectionStepResult(
            status=CollectionOutcomeStatus.INTERACTION_RETRYING,
            node_id=node_id,
            material_type=material_type,
            attempt_count=0,
            actual_yield=0,
            detection=det,
            message=f'presence_check_absent_{self._absent_frames}',
        )
