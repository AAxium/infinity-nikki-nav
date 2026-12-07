"""动态采集任务子系统（零 OK-script、零 pynput 依赖，彻底取代固定路线脚本）。

模块：
  - collector.py     : 采集交互与结果确认执行器（视觉存在性核验、受控 F 键交互与数据库回写）
  - state_machine.py : 17 状态动态采集任务状态机（合法转移校验、驻留超时与终态全键释放）
  - engine.py        : 端到端动态采集任务调度引擎 CollectionTaskEngine
"""
from core.task.collector import (
    CollectionInteractor,
    CollectionOutcomeStatus,
    CollectionStepResult,
    CollectorConfig,
)
from core.task.engine import (
    CollectionTaskEngine,
    TaskEngineConfig,
    TaskTelemetrySnapshot,
)
from core.task.state_machine import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    CollectionStateMachine,
    InvalidStateTransitionError,
    StateTransitionRecord,
    TaskState,
)

__all__ = [
    'CollectionOutcomeStatus',
    'CollectorConfig',
    'CollectionStepResult',
    'CollectionInteractor',
    'TaskState',
    'TERMINAL_STATES',
    'ALLOWED_TRANSITIONS',
    'StateTransitionRecord',
    'InvalidStateTransitionError',
    'CollectionStateMachine',
    'TaskEngineConfig',
    'TaskTelemetrySnapshot',
    'CollectionTaskEngine',
]
