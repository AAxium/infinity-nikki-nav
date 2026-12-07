# 项目当前状态（PROJECT_STATUS）

- **当前阶段**：`P2 待用户最终验收（阻塞等待批准进入 P3）`
- **子任务进度**：
  - `P0`（`P0-01` / `P0-02` / `P0-03`）：**已审批通过** → [docs/p0/](./docs/p0/)
  - `P1`（`P1-01` ~ `P1-05` + `P1-VERIFY`）：**已正式验收签收**（34/34 P1 单测通过；多场景离线基准定位成功率 `100.0%`、平均位置误差 `0.367 px`、平均朝向误差 `0.065°`、安全停车率 `100.0%`）
  - `P2-01`（`core/mapping/` 双向坐标变换引擎 `coords.py` + 多区域地图注册中心 `region.py`）：**已完成（6/6 单测通过；线性/旋转仿射 100 点双向闭环最大误差 `1.214e-13 px` / `2.344e-13 px`）**
  - `P2-02`（`core/mapping/` 地形通行与动态障碍层 `terrain.py` + 传送点拓扑路网 `waypoints.py`）：**已完成（7/7 单测通过；7 类地形代价、软/硬动态障碍与过期清理、视线检测、`routes/_stations.json` 5 站台无序适配）**
  - `P2-03`（`core/storage/db.py` SQLite WAL 持久化引擎 + `core/resource/manager.py` 动态资源全生命周期管理器）：**已完成（5/5 单测通过；WAL 跨重启持久化、空间检索、冷却自动恢复、失效屏蔽、动态发现去重与 JSON 双向同步）**
  - `P2-04`（`tools/migrate_legacy_routes.py` 历史路线去序迁移工具 + `tests/test_p2_mapping_and_resource.py` 端到端整合验收）：**已完成（3/3 新单测通过；真实 `routes/` 提取 1 区域 / 5 传送点 / 29→28 去重无序资源点；全量 302 项回归通过）**
- **基线代码状态**：既有 `tasks/` / `tools/` / `console/` / `work/` / `routes/` 与 247 项旧单测零破坏；`core/`、`tools/eval_p1_vision.py` 与 `tools/migrate_legacy_routes.py` 对 `ok` / `pynput` / `PySide6` / `shiboken6` 零依赖；全量 302 项单测通过。
- **当前阻塞项**：**P2 开发与离线验收全部完成，等待用户最终验收并批准进入 P3（双层动态路线规划器）**。
