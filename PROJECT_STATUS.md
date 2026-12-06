# 项目当前状态（PROJECT_STATUS）

- **当前阶段**：`P1 待用户最终验收（阻塞等待批准进入 P2）`
- **子任务进度**：
  - `P0`（`P0-01` / `P0-02` / `P0-03`）：**已审批通过** → [docs/p0/](./docs/p0/)
  - `P1-01`（`core/` 基础设施：数据契约、独立安全急停总线、纯 Win32 窗口定位与零泄漏 `BitBlt` 捕获）：**已完成（11/11 单测通过）**
  - `P1-02`（`core/vision/` 圆形小地图去 UI 边框预处理与角色朝向/角速度估计）：**已完成（8/8 单测通过；24 角度平均误差 `0.612°` / 最大 `2.237°`；`world.png` 单帧 `0.670 ms`）**
  - `P1-03`（`core/vision/camera_motion.py` + `core/vision/minimap_locator.py` 两阶段定位与 2D 滤波）：**已完成（5/5 单测通过；50 帧轨迹平均误差 `0.454 px` / 最大 `1.961 px` / Tracking `98.0%` / `2.244 ms`）**
  - `P1-04`（`core/vision/confidence.py` 4 级定位置信度与递进恢复状态机）：**已完成（6/6 单测通过）**
  - `P1-05`（`core/vision/pipeline.py` 统一流水线门面、`tools/eval_p1_vision.py` 离线基准与验收回填）：**已完成（4/4 新单测通过；全量 281 项回归通过；多场景离线基准定位成功率 `100.0%`、平均误差 `0.367 px`）**
- **基线代码状态**：既有 `tasks/` / `tools/` / `console/` / `work/` / `routes/` 与 247 项旧单测零破坏；`core/` 与 `tools/eval_p1_vision.py` 对 `ok` / `pynput` / `PySide6` / `shiboken6` 零依赖；全量 281 项单测通过。
- **当前阻塞项**：**P1 开发与离线验收全部完成，等待用户最终验收并批准进入 P2（多区域地图坐标系与 SQLite/JSON 资源数据库）**。
