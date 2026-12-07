"""动态采集任务子系统（零 OK-script、零 pynput 依赖）。

模块：
  - collector.py : 采集交互与结果确认执行器（视觉存在性核验、受控 F 键交互与数据库回写）
"""
from core.task.collector import (
    CollectionInteractor,
    CollectionOutcomeStatus,
    CollectionStepResult,
    CollectorConfig,
)

__all__ = [
    'CollectionOutcomeStatus',
    'CollectorConfig',
    'CollectionStepResult',
    'CollectionInteractor',
]
