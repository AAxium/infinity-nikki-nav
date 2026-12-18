# 系统架构说明书（ARCHITECTURE）

> 对应定稿方案：[docs/p0/REFACTOR_PLAN.md](./docs/p0/REFACTOR_PLAN.md)

## 1. 七大核心模块层级架构

```text
+-------------------------------------------------------------------+
|  交互与调度层：start_gui.py (Tk) / start_nav.py / start_flow.py / start_daily.py |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|  [Task] core/task/  (17 状态采集任务引擎：10 主态 + 7 异常态)       |
+-----------------+-------------------------------+-----------------+
                  |                               |
                  v                               v
+---------------------------------+ +-------------------------------+
| [Planner] core/planner/         | | [Movement] core/movement/     |
|  L1: 目标选择 (收益-成本评分)    | |  PID 航向纠偏 + 路径跟随 FSM   |
|  L2: 加权 A*/Dijkstra + 平滑     | |  偏航/卡死脱困 + 单目标拾取隔离 |
|  Replanner: 动态重规划触发器     | +---------------+---------------+
+--------+---------------+--------+                 |
         |               |                          |
         v               v                          v
+----------------+ +----------------+   +---------------------------+
| [Mapping]      | | [Resource]     |   | [Vision] core/vision/     |
| core/mapping/  | | core/resource/ |   | 圆形小地图去边预处理       |
| 多区域坐标变换  | | 材料与点位状态  |   | 局部模板 + 特征重同步定位  |
| 可通行/障碍网格 | | 置信度与刷新   |   | 朝向 + 仿射校验 + 4级置信度 |
+--------+-------+ +-------+--------+   +-------------+-------------+
         |                 |                          |
         +--------+--------+                          v
                  v                     +---------------------------+
         +-----------------+            | [Input] core/input_ctrl/  |
         | [Storage]       |            | Win32 窗口/BitBlt(WGC预留) |
         | SQLite + JSON   |            | ctypes SendInput + 键位表  |
         | (data/nav.db)   |            +-------------+-------------+
         +-----------------+                          |
                                                      v
                                        +---------------------------+
                                        | [Safety] core/safety.py   |
                                        | F12/End + 控制台急停 + 失焦|
                                        +---------------------------+
```

## 2. 模块边界铁律
1. **单向依赖**：严禁循环依赖；严禁在 `core/` 中出现大一统主脚本或跨层直接操控键鼠。
2. **数据与执行分离**：`Mapping` / `Resource` / `Storage` 零 UI、零输入耦合；`Planner` 纯离线可测。
3. **双层规划分离**：目标选择（选哪个资源点）与路径规划（如何避障到达该点）必须分属独立组件。

## 3. 核心数据契约（`core/contracts.py`）
- `FramePacket`：原始 BGR 帧、单调时间戳、窗口句柄、客户区矩形、前台标志、捕获后端。
- `WorldCoord`：显式绑定 `region_id`、`x`、`y`、`layer` 与 `coord_space`，禁止隐式跨坐标系混算。
- `PoseEstimate`：当前位置、朝向角、4 级置信度（`HIGH/MEDIUM/LOW/LOST`）、匹配分与仿射运动一致性标志。
- `RegionMap`：区域底图元数据、变换矩阵、校准残差 `calibration_rms_px`、可通行网格、动态障碍热区与传送点表。
- `ResourceNode` / `TargetCandidate` / `PlannedPath` / `ControlCommand` / `TaskState`。

## 4. 安全熔断链路
- **触发源（同等最高优先级）**：物理热键 `F12/End`、桌面与控制台急停指令（`start_gui.py` / `console/control.py` 线程安全写入共享信号文件 `logs/control/emergency_stop.json`）、游戏窗口失焦、路线总超时。
- **响应动作**：`core/safety.py` 立即阻断所有新指令，经 `KeyStateTracker` + Win32 `SendInput` 强制释放全部移动键与鼠标键，落盘 `fault_snapshot.json` 与现场截图，状态机切入 `ABORTED_SAFE`（历史任务进入 `TASK_PAUSED` / `TASK_FAILED`），**严禁自动重启**。
