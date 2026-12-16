"""17 状态动态采集任务状态机（零 OK-script、零 pynput 依赖）。

精确包含 17 个状态：
  1.  IDLE
  2.  PRECHECK_SAFETY
  3.  LOCALIZING
  4.  EVALUATING_QUOTA
  5.  PLANNING_TARGET
  6.  PREPARING_TELEPORT
  7.  EXECUTING_TELEPORT
  8.  NAVIGATING
  9.  RECOVERING_STUCK
  10. RECOVERING_LOCALIZATION
  11. REPLANNING
  12. APPROACHING_COLLECTIBLE
  13. VERIFYING_PRESENCE
  14. INTERACTING_COLLECT
  15. CONFIRMING_COLLECTION
  16. COMPLETED
  17. ABORTED_SAFE
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, List, Optional, Set


class TaskState(str, Enum):
    """端到端动态采集任务 17 状态枚举。"""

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


TERMINAL_STATES: Set[TaskState] = {TaskState.COMPLETED, TaskState.ABORTED_SAFE}

# 显式合法状态转移表（任意非终态均允许进入 ABORTED_SAFE 执行安全熔断）
ALLOWED_TRANSITIONS: Dict[TaskState, Set[TaskState]] = {
    TaskState.IDLE: {TaskState.PRECHECK_SAFETY, TaskState.ABORTED_SAFE},
    TaskState.PRECHECK_SAFETY: {TaskState.LOCALIZING, TaskState.ABORTED_SAFE},
    TaskState.LOCALIZING: {
        TaskState.EVALUATING_QUOTA,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.ABORTED_SAFE,
    },
    TaskState.EVALUATING_QUOTA: {
        TaskState.PLANNING_TARGET,
        TaskState.COMPLETED,
        TaskState.ABORTED_SAFE,
    },
    TaskState.PLANNING_TARGET: {
        TaskState.PREPARING_TELEPORT,
        TaskState.NAVIGATING,
        TaskState.APPROACHING_COLLECTIBLE,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.COMPLETED,
        TaskState.ABORTED_SAFE,
    },
    TaskState.PREPARING_TELEPORT: {
        TaskState.EXECUTING_TELEPORT,
        TaskState.NAVIGATING,
        TaskState.REPLANNING,
        TaskState.ABORTED_SAFE,
    },
    TaskState.EXECUTING_TELEPORT: {
        TaskState.LOCALIZING,
        TaskState.NAVIGATING,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.ABORTED_SAFE,
    },
    TaskState.NAVIGATING: {
        TaskState.APPROACHING_COLLECTIBLE,
        TaskState.RECOVERING_STUCK,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.REPLANNING,
        TaskState.PREPARING_TELEPORT,
        TaskState.EVALUATING_QUOTA,
        TaskState.COMPLETED,
        TaskState.ABORTED_SAFE,
    },
    TaskState.RECOVERING_STUCK: {
        TaskState.NAVIGATING,
        TaskState.APPROACHING_COLLECTIBLE,
        TaskState.REPLANNING,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.ABORTED_SAFE,
    },
    TaskState.RECOVERING_LOCALIZATION: {
        TaskState.LOCALIZING,
        TaskState.EVALUATING_QUOTA,
        TaskState.NAVIGATING,
        TaskState.REPLANNING,
        TaskState.ABORTED_SAFE,
    },
    TaskState.REPLANNING: {
        TaskState.EVALUATING_QUOTA,
        TaskState.PLANNING_TARGET,
        TaskState.PREPARING_TELEPORT,
        TaskState.NAVIGATING,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.COMPLETED,
        TaskState.ABORTED_SAFE,
    },
    TaskState.APPROACHING_COLLECTIBLE: {
        TaskState.VERIFYING_PRESENCE,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.REPLANNING,
        TaskState.ABORTED_SAFE,
    },
    TaskState.VERIFYING_PRESENCE: {
        TaskState.INTERACTING_COLLECT,
        TaskState.REPLANNING,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.ABORTED_SAFE,
    },
    TaskState.INTERACTING_COLLECT: {
        TaskState.CONFIRMING_COLLECTION,
        TaskState.REPLANNING,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.ABORTED_SAFE,
    },
    TaskState.CONFIRMING_COLLECTION: {
        TaskState.EVALUATING_QUOTA,
        TaskState.INTERACTING_COLLECT,
        TaskState.REPLANNING,
        TaskState.RECOVERING_LOCALIZATION,
        TaskState.COMPLETED,
        TaskState.ABORTED_SAFE,
    },
    TaskState.COMPLETED: {TaskState.IDLE},
    TaskState.ABORTED_SAFE: {TaskState.IDLE},
}


@dataclass(frozen=True)
class StateTransitionRecord:
    """单次状态转移审计记录。"""

    from_state: TaskState
    to_state: TaskState
    reason: str
    timestamp: float
    prev_dwell_sec: float


class InvalidStateTransitionError(ValueError):
    """非法状态机跳转异常。"""


class CollectionStateMachine:
    """带合法性校验、驻留时长追踪、超时检测与终态全键释放回调的 17 状态机。"""

    def __init__(
        self,
        on_terminal_release: Optional[Callable[[], None]] = None,
        state_timeouts_sec: Optional[Dict[TaskState, float]] = None,
    ) -> None:
        self._current_state: TaskState = TaskState.IDLE
        self._previous_state: Optional[TaskState] = None
        self._state_entered_at: float = 0.0
        self._history: List[StateTransitionRecord] = []
        self._dwell_totals: Dict[TaskState, float] = {s: 0.0 for s in TaskState}
        self._on_terminal_release = on_terminal_release
        self._state_timeouts: Dict[TaskState, float] = dict(state_timeouts_sec or {})

    @property
    def current_state(self) -> TaskState:
        return self._current_state

    @property
    def previous_state(self) -> Optional[TaskState]:
        return self._previous_state

    @property
    def state_entered_at(self) -> float:
        return self._state_entered_at

    @property
    def history(self) -> List[StateTransitionRecord]:
        return list(self._history)

    @property
    def is_terminal(self) -> bool:
        return self._current_state in TERMINAL_STATES

    def dwell_sec(self, now_ts: float) -> float:
        return max(0.0, float(now_ts) - self._state_entered_at)

    def is_state_timed_out(self, now_ts: float) -> bool:
        limit = self._state_timeouts.get(self._current_state)
        if limit is None:
            return False
        return self.dwell_sec(now_ts) >= float(limit)

    def reset(self, now_ts: float = 0.0) -> None:
        self._current_state = TaskState.IDLE
        self._previous_state = None
        self._state_entered_at = float(now_ts)
        self._history.clear()
        self._dwell_totals = {s: 0.0 for s in TaskState}

    def transition_to(
        self,
        next_state: TaskState,
        reason: str,
        now_ts: float,
    ) -> StateTransitionRecord:
        """执行受控状态转移；非法跳转抛出 InvalidStateTransitionError，进入终态强制触发全键释放。"""
        ts = float(now_ts)
        if next_state == self._current_state:
            rec = StateTransitionRecord(
                from_state=self._current_state,
                to_state=next_state,
                reason=reason,
                timestamp=ts,
                prev_dwell_sec=0.0,
            )
            return rec

        allowed = ALLOWED_TRANSITIONS.get(self._current_state, set())
        if next_state not in allowed:
            raise InvalidStateTransitionError(
                f'非法状态转移: {self._current_state.value} -> {next_state.value} (reason={reason!r})'
            )

        dwell = self.dwell_sec(ts) if self._state_entered_at > 0.0 else 0.0
        self._dwell_totals[self._current_state] += dwell
        rec = StateTransitionRecord(
            from_state=self._current_state,
            to_state=next_state,
            reason=str(reason),
            timestamp=ts,
            prev_dwell_sec=dwell,
        )
        self._history.append(rec)
        self._previous_state = self._current_state
        self._current_state = next_state
        self._state_entered_at = ts

        if next_state in TERMINAL_STATES and self._on_terminal_release is not None:
            self._on_terminal_release()

        return rec
