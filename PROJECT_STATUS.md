# 项目当前状态（PROJECT_STATUS）

- **当前阶段**：`P3 阶段进行中（双层动态路线规划：已完成 P3-01 ~ P3-03，等待 P3-04 收口验收）`
- **子任务进度**：
  - `P0`（`P0-01` / `P0-02` / `P0-03`）：**已审批通过** → [docs/p0/](./docs/p0/)
  - `P1`（`P1-01` ~ `P1-05` + `P1-VERIFY`）：**已正式验收签收**（34/34 P1 单测通过；多场景离线基准定位成功率 `100.0%`、平均位置误差 `0.367 px`、平均朝向误差 `0.065°`、安全停车率 `100.0%`）
  - `P2`（`P2-01` ~ `P2-04` + `P2-VERIFY`）：**已正式验收签收**（21/21 P2 单测通过；双向坐标变换误差 `< 2.4e-13 px`、7 类地形与动态障碍、SQLite WAL 持久化、真实 `routes/` 提取 1 区域 / 5 传送点 / 28 无序资源点）
  - `P3-01`（`core/planner/target_selector.py` Tier-1 动态目标选择器）：**已完成（5/5 单测通过；多材料配额紧迫度与满额过滤、传送点加速可达估算、滞回防抖与受阻降权）**
  - `P3-02`（`core/planner/pathfinder.py` Tier-2 地形加权 A* 寻路与视线平滑）：**已完成（6/6 单测通过；8 邻域加权 A*、防穿角、动态避障、传送点混合路由与 LOS 平滑；60×60 障碍图单次寻路均值 `16.214 ms`）**
  - `P3-03`（`core/planner/replanner.py` 7 类事件动态重规划引擎 + `core/planner/pipeline.py` 统一门面 `DynamicPlanner`）：**已完成（4/4 新单测通过；7 类重规划事件全覆盖、L1-L2 不可达自动顺位降级、SQLite `replan_events` 审计持久化）**
- **基线代码状态**：既有 `tasks/` / `tools/` / `console/` / `work/` / `routes/` 与 247 项旧单测零破坏；`core/`、`tools/eval_p1_vision.py` 与 `tools/migrate_legacy_routes.py` 对 `ok` / `pynput` / `PySide6` / `shiboken6` 零依赖；全量 317 项单测通过。
- **当前阻塞项**：无（`P3-03` 已完成并同步至 `nav/main`，等待签发 `P3-04` 收口验收或后续任务单）。
