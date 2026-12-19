# 测试与十项核心验收指标追踪表（TEST_REPORT）

> 说明：本表追踪新独立架构（`core/`，P1–P5）的十项核心验收指标。严格区分「离线合成基准实测」「离线实机截图实测」与「实机在线跑动实测」，未测项明确标注为 `未验证`，严禁以模拟数据伪装实机结果。

## 2026-12-18 独立版桌面测试稳定性

- 环境：本 worktree 的独立 .venv，Python 3.12.8，依赖使用根目录 requirements.txt。
- 基线：377 项测试，1 项失败、4 项跳过；失败为 test_no_motion_and_focus_after_switch 的 focus_get() 返回 None。
- 修正：使用 focus_set() 请求窗口内焦点，使用 focus_lastfor() 验证分页后的目标控件，避免依赖 Windows 前台焦点或强制抢占其他应用。此断言仍要求焦点目标恰好为 DailyPanel。
- 验证：桌面专项 8 项通过；python -m unittest discover -s tests 共 377 项，OK (skipped=4)，耗时 48.959 秒。
- 范围：本地 Tk 与离线回归；本轮未进行真实游戏截图、游戏输入或日常任务执行，实机联调仍待完成。

## 1. 十项核心验收指标总表

| 序号 | 核心指标 | 目标验证阶段 | 当前状态 | 实测数值 / 证据路径 |
|---:|---|---|---|---|
| 1 | 定位成功率（连续帧有效定位占比） | P1 / P4 / P5 | `P1 离线已验证 / 实机在线未验证` | 离线合成多场景（70 帧）：**100.0%**（`tools/eval_p1_vision.py`）；实机在线跑动：`未验证（当前无运行中的游戏窗口）` |
| 2 | 定位误差（中位 / P95 / 最大地图像素误差） | P1 / P2 / P4 | `P1 离线已验证 / 实机真值未验证` | 离线合成多场景：**平均 0.367 px / P95 1.184 px / 最大 1.898 px**（50 帧轨迹单测：平均 0.454 px / 最大 1.961 px）；离线实机截图：`未验证（缺少世界坐标真值标注）` |
| 3 | 路径规划耗时（L1 选点 + L2 A* 寻路 ms） | P3 / P5 | `P3 离线已验证 / 实机未验证` | 离线多材料基准（`tools/eval_p3_planner.py`，`wishfield` 28 点 + 5 传送点，12 次连续规划）：**平均 1.339 ms / P95 2.751 ms / 最大 3.967 ms**（60×60 障碍图单次 A* 均值 `16.214 ms`）；实机在线：`未验证` |
| 4 | 路径到达率（动态目标成功到达占比） | P4 / P5 | `P4 离线仿真已验证 / 实机未验证` | 离线闭环动力学仿真（`tools/eval_p4_movement.py`，多弯道障碍带 + `0.35 world/s` 侧向扰动，5 目标连续导航）：**100.0%（5/5）**，平均横向偏航误差 `0.851`；实机在线：`未验证` |
| 5 | 采集成功率（交互并确认采集占比） | P5 | `P5 离线端到端仿真已验证 / 实机未验证` | 离线端到端多材料闭环基准（`tools/eval_p5_end_to_end.py`，`stardust:4 + starlight_crystal:2`，含 1 处空点屏蔽与 1 处沿途新发现抢占）：有效存在目标交互 **6/6 成功确认（100.0%）**，`NavDatabase.collection_logs` 实落库 6 条确认流水；实机在线采集：`未验证（当前无运行中的游戏窗口）` |
| 6 | 资源选择效率（单位时间有效采集产出 / 收益比） | P3 / P5 | `P3 离线已验证 / 实机未验证` | 离线多材料配额仿真（`stardust:8 + starlight_crystal:4`）：单步平均 **`0.2434` 产出/秒**，综合 **`10.746` 产出/分**；传送加速触发 2 次，平均省时 **78.0%**；实机在线：`未验证` |
| 7 | 动态重规划次数（点位失效/障碍/偏航触发） | P3 / P4 / P5 | `P3 离线已验证 / 实机未验证` | 离线 7 类事件全覆盖压测（`TARGET_COLLECTED` / `TARGET_UNAVAILABLE` / `NEW_RESOURCE_DISCOVERED` / `PATH_BLOCKED` / `OFF_ROUTE` / `REGION_CHANGED` / `GOAL_CHANGED`）：**7/7 响应准确率 100.0%**，审计落库 7 条；实机在线：`未验证` |
| 8 | 大地图打开次数（单次任务开图频次） | P4 / P5 | `P4 离线仿真已验证 / 实机未验证` | 离线常规 5 目标闭环导航：**0 次**；连续 5 帧失锁 + `REQUEST_SINGLE_MAP_CHECK` 冷却窗口内受限仅触发 **1 次**（`M` 键下发 1 次）；实机频次：`未验证` |
| 9 | 任务总耗时（端到端完成采集目标总时长） | P5 | `P5 离线端到端仿真已验证 / 实机未验证` | 离线端到端多材料闭环基准（`stardust:4 + starlight_crystal:2`，6 份目标产出达成 `COMPLETED`）：模拟游戏内总耗时 **13.1 s**（`131` 仿真步），端到端真实 CPU 总耗时 **916.41 ms**（单步全链路均值 **`6.9955 ms`**）；实机在线任务总耗时：`未验证` |
| 10 | 异常恢复成功率（丢定位/卡死/点位失效恢复占比） | P1 / P4 / P5 | `P4 离线仿真已验证 / 实机未验证` | P1 丢定位恢复 **100.0%**；P4 离线闭环压测（突发物理卡死四级脱困+Tier-4 障碍绕行、强制偏航重算、失锁开图限流与 F12 急停防粘滞）：**100.0%（3/3）**，低置信度/急停全键释放率 **100.0%**；实机在线：`未验证` |

## 2. P1 阶段专项实测明细（2026-12-07）

### 2.1 离线合成基准（`python tools/eval_p1_vision.py` 模式 A）
- **多场景覆盖**：平坦直线（20 帧）、急转弯变速（30 帧）、昼夜亮度变化 0.78x–1.18x（20 帧）、3 帧全白遮挡 + 1 帧远距离跳变 + 6 帧恢复。
- **定位精度**：平均误差 `0.367 px`、P95 `1.184 px`、最大 `1.898 px`（世界坐标均值误差 `0.367`），Tracking 占比 `95.71%`（67/70，仅 3 次场景冷启动 Re-sync）。
- **朝向精度**：多场景平均误差 `0.065°` / 最大 `0.281°`；`P1-02` 24 角度（`0°~345°` 步长 `15°`）平均误差 `0.612°` / 最大 `2.237°`（零 180° 反转）。
- **流水线耗时**：`VisionPipeline` 平均 `5.771 ms/帧`、P95 `4.169 ms/帧`（单帧纯 Tracking 均值 `2.244 ms`）。
- **安全与恢复**：低置信度安全停车触发率 `100.0%`、LOST 坐标置空率 `100.0%`、异常恢复成功率 `100.0%`。

### 2.2 离线实机截图实测（`python tools/eval_p1_vision.py` 模式 B）
- **样本范围**：`tests/images/` 9 张实机截图（`dataset/` 本地无 PNG 图像）。
- **`tests/images/world.png`**：有效地形掩膜占比 `58.76%`、遮挡比 `0.15%`、朝向解算 `-2.627°`（`conf=0.7855`）、预处理 + 朝向单帧耗时 `0.670 ms`。
- **非大世界界面（`map.png` / `dig.png` / `photo.png`）**：均未误报朝向（`heading_deg=None`）。
- **世界坐标真值误差**：`未验证（离线截图缺少世界坐标真值标注）`。

### 2.3 实机在线只读冒烟
- **状态**：`未验证（当前无运行中的游戏窗口）`（100% 只读检测，未发送任何键鼠）。

### 2.4 全量回归与 AST 零依赖门禁（P1 验收基线）
- **P1 专项测试（`P1-01 ~ P1-05`）**：`34 tests OK`（3.229s）
- **P1 收口全量回归测试**：`281 tests OK (skipped=4)`（247 项既有单测 + 34 项 P1 新单测，0 失败）
- **AST 纯度检查**：`core/` 全部文件与 `tools/eval_p1_vision.py` 对 `ok` / `pynput` / `PySide6` / `shiboken6` 导入数均为 **0**。

## 3. P2 阶段专项实测明细（2026-12-07）

### 3.1 独立地图子系统（`core/mapping/`）
- **双向坐标变换闭环精度（100 随机点）**：线性模式最大误差 `1.214e-13 px`、2×3 旋转仿射模式最大误差 `2.344e-13 px`（阈值 `< 1e-6 px`）；奇异矩阵与跨区域测距严格拦截。
- **多区域与旧数据只读适配**：`routes/_manifest.json` 无固定路点适配为 `wishfield`（`960×495`，原点 `(537.0, 373.0)`）；`routes/_stations.json` 无序解析 **5 个流转之柱**，边数为 `0`。
- **地形代价与动态障碍层**：7 类地形代价排序、越界与跨区安全拦截、软惩罚叠加与硬阻断、TTL 过期清理、Bresenham+精确圆交视线检测、JSON 序列化往返全部通过。

### 3.2 SQLite WAL 持久化与动态资源库（`core/storage/` + `core/resource/`）
- **SQLite WAL 跨重启持久化**：临时目录隔离测试下验证 `journal_mode=wal`、`resource_nodes`/`collection_logs`/`obstacle_hotspots`/`replan_events` 4 表关闭重启后 100% 完整恢复，工作区零 `.db` 残留。
- **动态资源生命周期**：空间半径/区域/材料/置信度检索、`mark_collected` 冷却隐藏与到期自动恢复、`mark_unavailable` 即时屏蔽、`report_discovered_node` 空间去重与置信度融合、JSON 无损双向同步全部通过。

### 3.3 历史路线去序迁移与端到端联调（`tools/migrate_legacy_routes.py`）
- **真实 `routes/` 迁移统计**：扫描 `8` 份 `P1–P8.json`，提取 `1` 个区域（`wishfield`）、`5` 个传送点、`29` 条原始采集点位，空间去重合并 `1` 处重复点后得到 **`28` 个无序独立资源节点**；所有导出节点零 `waypoint_index`/`step_order`/`next_node` 等固定路线序号字段。
- **地图 + 资源动态联动**：空间查点 → 动态硬障碍写入 `TerrainMap` 与 DB → 视线阻断与不可通行校验 → `mark_unavailable` + `replan_events` → 自动顺位重选次优目标 + 最近传送点查询全链路通过。
- **实机在线标定与采集回写**：`未验证（P3–P5 规划、控制与实机采集阶段待验证）`。

### 3.4 P2 回归与 AST 零依赖门禁
- **P2 专项测试（`P2-01 ~ P2-04`）**：`21 tests OK`（`0.752s`：`P2-01` 6 项、`P2-02` 7 项、`P2-03` 5 项、`P2-04` 3 项）。
- **全量回归测试**：`302 tests OK (skipped=4)`（247 项既有单测 + 34 项 P1 单测 + 21 项 P2 单测，0 失败）。
- **AST 纯度检查**：`core/` 全包与 `tools/migrate_legacy_routes.py` 对 `ok` / `pynput` / `PySide6` / `shiboken6` 导入数均为 **0**。

## 4. P3 阶段专项实测明细（2026-12-07）

### 4.1 离线双层规划仿真基准（`python tools/eval_p3_planner.py`）
- **仿真底图与种子**：基于真实 `routes/` 去序提取的 `wishfield`（1 区域 / 5 流转之柱 / 28 无序独立资源节点），叠加道路、草地、浅水与悬崖屏障带，临时目录 WAL 数据库隔离执行，零工作区残留。
- **场景 A（多材料配额连续动态调度）**：
  - 目标配额 `{"stardust": 8, "starlight_crystal": 4}` → `goal_completed: true`（执行 `12` 次连续规划，`11` 次采集重规划落库）。
  - L1+L2 端到端规划耗时：**平均 `1.339 ms` / P95 `2.751 ms` / 最大 `3.967 ms`**（远低于 `< 25.0 ms` 门禁）；另在 60×60 多障碍图单次 A* 基准实测均值 `16.214 ms`。
  - 资源选择效率：单步均值 **`0.2434` 产出/秒**、综合 **`10.746` 产出/分**；`TELEPORT_THEN_WALK` 触发 `2` 次，平均节省步行时间 **`78.0%`**。
- **场景 B（全部 7 类动态重规划事件全覆盖压测）**：
  - `NEW_RESOURCE_DISCOVERED`、`TARGET_COLLECTED`、`OFF_ROUTE`、`PATH_BLOCKED`、`TARGET_UNAVAILABLE`、`GOAL_CHANGED`、`REGION_CHANGED` **7/7 全部准确响应（`100.0%`）**，`NavDatabase.replan_events` 审计落库 `7` 条。
- **场景 C（防震荡与不可达顺位降级压测）**：
  - 滞回防抖：相近双点连续 `10` 轮微扰评估 **0 次震荡**。
  - 不可达降级：被悬崖围死的假最优目标 `fake_best_trapped` 自动跳过，顺位选中次优可达目标 `runner_up_ok`。
- **实机在线规划与控制联动**：`未验证（待 P4–P5 移动控制与实机任务闭环阶段验证）`。

### 4.2 P3 回归与 AST 零依赖门禁
- **P3 专项测试（`P3-01 ~ P3-04`）**：`17 tests OK`（`0.647s`：`P3-01` 5 项、`P3-02` 6 项、`P3-03` 4 项、`P3-04` 2 项）。
- **全量回归测试**：`319 tests OK (skipped=4)`（247 项既有单测 + 34 项 P1 + 21 项 P2 + 17 项 P3，0 失败）。
- **AST 纯度检查**：`core/` 全包与 `tools/eval_p3_planner.py` 对 `ok` / `pynput` / `PySide6` / `shiboken6` 导入数均为 **0**；`core/planner/target_selector.py` 与 Tier-2 寻路器零耦合。

## 5. P4 阶段专项实测明细（2026-12-07）

### 5.1 离线闭环导航仿真基准（`python tools/eval_p4_movement.py`，全 Mock 零物理输入）
- **仿真动力学闭环**：通过 `_VirtualInputPlant` 截获 `SafeInputExecutor` 派发的 `SendInput` 硬件扫描码与鼠标相对位移，在临时目录 WAL 数据库与多障碍地图上积分更新角色世界坐标与朝向并回喂 `RealtimeNavigationController`。
- **场景 A（多弯道带扰动连续多目标跟随）**：
  - 5 个跨悬崖屏障目标 + `0.35 world/s` 侧向扰动 → 路径到达率 **`100.0%`（5/5）**，平均横向偏航误差 **`0.851`**，平均到达步数 `102.0` 步，大地图打开次数 **`0`** 次。
- **场景 B（复杂障碍卡死四级脱困与强制偏航重规划）**：
  - 物理卡死注入：严格按 `TIER1_JUMP` → `TIER2_STRAFE` → `TIER3_BACKOFF` → `TIER4_BLOCKED_ESCALATE` 递进升级，前方自动注册 `1` 处硬阻断 `DynamicObstacle` 并触发 `PATH_BLOCKED` A* 绕行，最终成功抵达终点（`stuck_tier4_detour_arrived: true`）。
  - 航线外侧强制偏移 `28.0`：立即触发 `OFF_ROUTE` 重规划并闭环收敛到达终点（`off_route_replan_arrived: true`）。
- **场景 C（定位失锁频控开图与 F12 急停安全门禁）**：
  - 高速冲刺（`W + SHIFT`）途中连续注入 5 帧 `LOST` + `REQUEST_SINGLE_MAP_CHECK`：全部按键毫秒级释放（`0` 粘滞残留），15s 冷却窗内大地图 `"M"` 键仅触发 **`1` 次**。
  - 恢复后触发 `SafetyGuard` `F12` 急停：`W + SHIFT` 立即释放，后续 5 帧移动/转向指令产生 `0` 条硬件事件（安全释放率 **`100.0%`**）。
- **单步控制循环性能（`680` 仿真步）**：平均 **`0.0396 ms`** / P95 **`0.0451 ms`** / 最大 `1.8406 ms`。
- **实机在线键鼠驱动与走动验收**：`未验证（当前无运行中的游戏窗口，待 P5 实机联调验收）`。

### 5.2 P4 回归与 AST 零依赖门禁
- **P4 专项测试（`P4-01 ~ P4-04`）**：`17 tests OK`（`1.154s`：`P4-01` 6 项、`P4-02` 5 项、`P4-03` 4 项、`P4-04` 2 项）。
- **全量回归测试**：`336 tests OK (skipped=4)`（247 项既有单测 + 34 项 P1 + 21 项 P2 + 17 项 P3 + 17 项 P4，0 失败）。
- **AST 纯度检查**：`core/` 全包与 `tools/eval_p4_movement.py` 对 `ok` / `pynput` / `PySide6` / `shiboken6` 导入数均为 **0**；`core/input_ctrl/{keyboard.py,mouse.py}` 零 `PostMessage`/`SendMessage` 调用。

## 6. P5 阶段端到端专项实测明细（2026-12-07）

### 6.1 采集物检测与交互确认闭环（`P5-01`）
- **视觉检测（`core/vision/collectible_detector.py`）**：纯 OpenCV + NumPy 960×540 检测通过；`tests/images/` 实机截图夹具（`purple-rocks.png` / `shards.png` / `shore-flowers.png` / `map.png`）稳定无异常，其中 `map.png` 零误报 `F` 键拾取提示；全黑与全白过曝画面安全拦截。
- **采集交互执行器（`core/task/collector.py`）**：到点存在性多帧核验 → 静止冷却单次 `F` 键交互 → 目标与提示消失确认回写 `COLLECTED_COOLDOWN` 与 `collection_logs`；空点即时 `UNAVAILABLE_DEPLETED`（0 次无效按键）；重试超时与急停/失焦安全阻断全路径通过。

### 6.2 17 状态动态采集任务引擎与独立运行时（`P5-02` ~ `P5-03`）
- **17 状态机（`core/task/state_machine.py`）**：精确 17 态枚举、合法转移表校验、非法跳转抛出 `InvalidStateTransitionError`，进入 `COMPLETED`/`ABORTED_SAFE` 终态强制触发全键释放回调。
- **独立主入口与控制台集成（`core/app.py` + `start_nav.py` + `console/{data,control}.py`）**：`AutonomousCollectorApp(dry_run=True)` 自动从真实 `routes/` 去序注入 1 区域 / 5 传送点 / 28 无序资源种子；`start_nav.py --dry-run --goal stardust=2 --max-ticks 10` 正常输出遥测 JSON 并退出码 `0`；Web 控制台 `nav_start` / `nav_stop` / `nav_emergency_stop` 指令信箱与 `build_dashboard_payload().autonomous_nav` 零破坏联动，急停单步触发 `SafetyGuard` 熔断与零粘滞释放。

### 6.3 端到端全链路仿真基准（`python tools/eval_p5_end_to_end.py`，全 Mock 零物理输入）
- **Scenario A（多材料端到端动态采集闭环，`stardust:4 + starlight_crystal:2`）**：
  - 终态：`COMPLETED`（`exit_reason: goal_completed`），配额 100% 达成（`collected_counts == target_counts`）。
  - 有效采集成功率：**`100.0%`（6/6）**，`depleted_fallbacks: 1`（首个空点即时屏蔽并动态重选），`discovered_nodes_count: 1`（沿途新发现星光结晶自动入库抢占），`off_route_perturbation_injected: true`（横向偏移 `+18.0` 动态重算收敛）。
  - 任务总耗时：模拟游戏内耗时 **`13.1 s`**（`131` 步），端到端真实 CPU 总耗时 **`916.41 ms`**（单步全链路均值 **`6.9955 ms`**）。
  - 遥测与落库：`replan_count: 3`、`map_open_count: 0`、`db_confirmed_logs: 6`、`db_replan_events: 3`、`visited_states_count: 11`、`sticky_keys_remaining: 0`。
- **Scenario B（控制台急停与冷却耗尽安全退出）**：
  - `NAVIGATING` 移动中由指令信箱下发 `nav_emergency_stop` → 单步切入 `ABORTED_SAFE`、`safety_guard.is_stopped == True`、零粘滞按键（急停全键释放率 **`100.0%`**）。
  - 全区域 28 个资源点进入冷却后启动任务 → `4` 步内安全退出 `ABORTED_SAFE`（`NO_REACHABLE_TARGETS`），无死循环空转。
- **实机在线全链路采集验收**：`未验证（当前无运行中的游戏窗口，严禁伪造实机结果）`。

### 6.4 P5 回归与全仓库 AST 零依赖终检
- **P5 专项测试（`P5-01 ~ P5-04`）**：`16 tests OK`（`4.668s`：`P5-01` 5 项、`P5-02` 5 项、`P5-03` 4 项、`P5-04` 2 项）。
- **全仓库全量回归测试**：`352 tests OK (skipped=4)`（247 项既有旧单测 + 34 项 P1 + 21 项 P2 + 17 项 P3 + 17 项 P4 + 16 项 P5，0 失败）。
- **全仓库新架构 AST 终检**：扫描 `core/` 全部 `.py` 文件、`start_nav.py` 及 `tools/{eval_p1_vision,migrate_legacy_routes,eval_p3_planner,eval_p4_movement,eval_p5_end_to_end}.py`，对 `ok` / `pynput` / `PySide6` / `shiboken6` 导入数均为 **0**。

## 7. 实机在线联调检查清单与启动指引

> 在启动真实 Windows《无限暖暖》游戏客户端进行首次在线联调前，请依次确认以下清单：

1. **前置环境与窗口核对**
   - 以管理员权限启动终端（与 UE5 游戏进程权限一致，确保 `SendInput` 硬件扫描码可送达游戏窗口）。
   - 游戏设置为无边框窗口或窗口化模式，进入大世界正常视角（无遮挡弹窗），确认分辨率与小地图未被自定义 HUD 遮挡。
2. **离线冒烟与种子库预检（零键鼠发送）**
   ```powershell
   python start_nav.py --dry-run --goal stardust=2 --max-ticks 20
   ```
   确认退出码为 `0` 且 `seed_stats.deduplicated_resources == 28`。
3. **小额实机试跑启动命令**
   ```powershell
   python start_nav.py --goal stardust=3 --db data/nav.db --seed-routes routes --max-duration 300
   ```
   - 若当前未运行游戏窗口，程序会安全打印提示并以退出码 `0` 立即退出，绝不向桌面盲发任何键鼠。
4. **物理级安全急停与 Star-Console 监控验证**
   - **物理急停热键**：运行中随时按下 `F12` 或 `End`，`SafetyGuard` 将毫秒级锁定并调用 `release_all()` 释放全部已按下按键，引擎单步切入 `ABORTED_SAFE`。
   - **Star-Console Web 监控台**：通过 `console/data.py`（`autonomous_nav` 字段）实时观测 17 状态机进度、多材料配额、定位置信度与重规划次数；通过 `console/control.py` 的 `nav_emergency_stop` 可跨进程触发同等优先级的物理级急停。
   - **窗口失焦保护**：切出游戏窗口瞬间自动释放全部移动按键，持续失焦超过 `max_unfocused_sec` 自动进入 `ABORTED_SAFE`。

## 8. P6-01 历史固定路线清理与纯 3D 大世界视频学习实测（2026-12-07）

- **历史固定路线彻底清理**：已删除 `routes/P1.json`–`P8.json` 全部 8 个文件，底图基础资产（`_map-frame.png` / `_manifest.json` / `_stations.json`）迁移至 `maps/wishfield/`；`core/app.py` 与 `start_nav.py` 默认基于 `maps/wishfield/` 与视频学习库运行，不再依赖 `routes/`。
- **合成 `.mp4` 跑图视频大世界学习实测（`tests/test_p6_01_video_open_world_learning.py`）**：
  - 全链路无大地图标记（Pins）解析：左上角圆形小地图经 `VisionPipeline` 连续定位，走过轨迹栅格自动由 `FLAT_GRASS` 升级为 `TerrainType.ROAD`（`learned_road_cells >= 4`）；
  - 3D 主画面经 `CollectibleDetector.from_profiles_json('configs/collectible_profiles.json')` + `PickupEventTracker` 检测到紫粉星尘与 `F` 拾取提示出现后消失，完成高置信度拾取锚定（`pickup_events_confirmed >= 1`），并结合多帧视野发现经 `ResourceManager.report_discovered_node` 聚类写入临时 WAL SQLite 与 `learned_world.json`；
  - `start_nav.py --learn-video <mp4> --learn-only` CLI 端到端退出码 `0` 并输出结构化 JSON 学习报告。
- **真实玩家跑图录像实测**：
  - `P6-03` 已对 `videos/星光的追寻全地图收集跟跑教程_上.mp4`（`1280×720`, `30 FPS`, `18917` 帧）与 `_下.mp4`（`1280×720`, `30 FPS`, `18274` 帧）执行诊断与全量重跑（抽样 `6199` 帧，零崩溃退出码 `0`）：
    - 实测真机小地图圆心为 `(90.0, 82.0), r≈50.7`（较原硬编码 `(90.0, 60.0), r=53` 存在 `+22 px` 纵向偏移），`MinimapPreprocessor(auto_detect_circle=True)` 已自动对齐；
    - 实测校准暖金白四芒星光球 HSV（`H∈[1,18], S∈[24,66], V∈[210,255]`）并启用 `ContactPickupTracker` 后，无 `F` 提示触碰吸收事件检出 **`324` 次**（修复前 `0` 次）；
    - 如实记录定位瓶颈：两集录像实际区域为心愿原野/花焰群岛（蜗牛农场/落石谷/迷雾森林/纪念山地等），而当前 `maps/wishfield/_map-frame.png` 实为星海总览底图，导致有效定位帧仅 `21/6199`（`0.34%`），后续补充对应区域底图后即可全图精确定位。
- **AST 纯度与全量回归**：`core/` + `start_nav.py` + `tools/{learn_from_video,build_region_map,extract_map_from_video,capture_region_map,probe_input_channels,visualize_learned_world,analyze_live_trace}.py` 违规导入为 **0**；P6-01~P6-13 共 47 项单测通过，全仓库全量 **399 项单测全部通过**（`OK (skipped=13)`）。
- **P6-13 运动遥测录制、PID 防过冲阻尼与 3 级卡死脱困验证（2026-12-11）**：
  - 单测验证 `configs/v34_nav_params.json` 中 `pid_damping_and_recovery` 参数加载、`HeadingPIDController` 航向死区 `6.0°`/单步最大转向像素限幅 `90 px`/slew-rate 平滑 `10°–12°/步` 与 `PathFollower` `55°` 大偏角原地转向门控；
  - 单测验证 `UnstuckRecoveryController(staged_3tier_mode=True)` 1 级跳跃观察 → 2 级后退+侧移跳跃 → 3 级障碍写入+`request_target_reselect` 换点完整递进、脱困后自动重置计时器，以及 `F12` 急停打断零按键粘滞；
  - 单测验证 `start_nav.py --trace-movement` JSONL 录制与 `tools/analyze_live_trace.py` 转向翻转率、有效奔跑占比、卡死脱困次数与平均单点采集耗时计算。
- **P6-12 学习点位叠图可视化与只读异常审计验证（2026-12-11）**：
  - 单测验证 `tools/visualize_learned_world.py` 零禁用依赖、世界坐标到像素投影精度、四类异常规则（`out_of_bounds` / `isolated_from_road` / `near_duplicate` / `low_texture_surface`）准确检出、`--prune-dry-run` 严格零写库以及 `--apply-prune` 先执行 SQLite 原子备份再清洗并同步 `learned_world.json`。
  - 对真实 `data/nav.db`（6 区域共 `226` 节点）执行 `--prune-dry-run` 只读审计与叠图导出：检出越界 `37`、孤立 `107`、疑似重复 `15`、低纹理 `118`（待清洗候选 `127`，`applied=false` 零写库），已生成 6 张单区叠图、`cache/map_audit/overview_6regions.png` 与 `cache/map_audit/audit_report.json`。
- **P6-10 多通道输入后端、输入通道探针、稳定性修复与纯只读领航验证（2026-12-10）**：
  - **多通道输入后端（`--input-backend`）**：对齐 64 位 `user32.SendInput` `argtypes`（`sizeof(INPUT) == 40`），实现 `scancode`、`dev_compat`（复刻 Dev/`pynput` 同时填充 `wVk` 与 `MapVirtualKeyW` `wScan`）、`hwnd_msg`（`find_viewport_hwnd` 定位 UE5 子视口并投递带扫描码 `lParam` 的 `WM_KEYDOWN`/`WM_KEYUP`）、`xinput`（可选 `vgamepad` 虚拟 Xbox 手柄，未安装时优雅降级为 `dev_compat`）与 `serial_hid`（标准串口 USB HID 行协议）；全部通道统一绑定 `SafetyGuard`（`F12`/`End` 急停全键释放）。
  - **实机输入通道探针（`tools/probe_input_channels.py`）**：全 Mock 单测验证无窗口安全零输入退出、像素 MAD 有效通道自动判定与 `F12` 急停即时中止；非管理员终端实跑如实返回 `status="no_game_window"`, `inputs_sent=0`（需在管理员 PowerShell 中运行以访问管理员权限游戏窗口）。
  - 实机 `--probe-live --focus-game --region stoneville` 实测锁定真实 `1920×1080` 游戏窗口：`minimap.center_norm=[90.6, 61.8]`, `radius_px=53`, `score=0.826`, `locked_scale=0.14`, `confidence_level=HIGH`, `inputs_sent=0`；
  - 单测验证收紧后的 `starlight_pursuit` 在大面积暖色草地/阳光背景干扰下 `discovered_nodes_count=0`、`replan_count=0`；`REPLANNING` 连续 3 帧 `pose=None` 自动转 `RECOVERING_LOCALIZATION` 并在恢复后无缝续跑；
  - `--assist-mode` 全程严格 `0` 次键盘/鼠标 `SendInput`，准确解算相对偏转角、中文方向指引（`直行`/`左前方`/`右前方`/`向后掉头`）与剩余距离并写入 `nav_runtime_v1` 遥测与 1 Hz 心跳，手动靠近目标自动完成触碰销点并切换下一节点。
- **P6-09 实机运行时参数对齐、触碰采集模式与 `--probe-live` 探针验证（2026-12-09）**：
  - `AutonomousCollectorApp._build_vision_pipeline_for_region` 对 `<=1280px` 全景底图与自适应配置自动启用 `auto_detect_circle=True`、`multiscale_enabled=True`、`min_multiscale_tpl_px=14` 与 `(0.14..1.0)` 多尺度，单测验证 `1024×1024` 底图 `0.20x` 小地图零输入探针精准锁定；
  - `configs/collectible_profiles.json` 为 `starlight_pursuit` 标记 `"interaction_mode": "contact"`，`CollectionInteractor` + `CollectionTaskEngine` 验证无 `F` 提示零按键自动确认采集并回写 `COLLECTED_COOLDOWN`，同时保留 `stardust` 的 `F` 键交互逻辑；
  - `start_nav.py --probe-live --dry-run --region wishfield` CLI 退出码 `0`，输出 `live_probe_v1` JSON 且 `inputs_sent == 0`。
- **P6-08 异构底图多尺度粗筛修复与全 6 区域双集实跑验收（2026-12-09）**：
  - **10 帧抽样标定**：上集后段（50%–90%）与下集（10%–90%）各 5 帧在 `breezy_meadow`/`stoneville`/`wishing_woods`/`abandoned_district` 纯净全景底图上全部于 `0.14x–0.22x` 达到 `0.6911–0.8879` 峰值。
  - **全 6 区域双集重跑实测**（`breezy_meadow,stoneville,wishing_woods,abandoned_district,firework_isles,star_sea`，`2.0 FPS` 共 `2481` 抽样帧，总耗时 `600.7 s`）：
    - **上集定位率**：`3.57% -> 56.58%`（`714/1262` 帧，`contact_pickups=172`、`sighting=33`、`learned_nodes=135`、`ROAD=286` 格）；
    - **下集定位率**：`0.00% -> 58.74%`（`716/1219` 帧，`contact_pickups=119`）；
    - **双集综合**：综合定位率 **`57.64%`**（`1430/2481` 帧，较修复前 `1.81%` 提升 **31.8 倍**），覆盖全部 **6 个区域**，落库 **`222` 个独立 `starlight_pursuit` 节点**（`stoneville: 103`、`firework_isles: 73`、`breezy_meadow: 19`、`wishing_woods: 17`、`star_sea: 7`、`abandoned_district: 3`），累计 **`511` 格 `ROAD` 可通行走廊**；
    - **`start_nav.py --dry-run` 闭环**：自动注册 8 区域并切换至 `stoneville`（103 节点），成功锁定 `stoneville:starlight_pursuit:f1b19476fa` 并完成采样采集（`collections_succeeded=1`）。
- **P6-07 鼠标左键拖拽抓图、跨区学习提速与多区域主程序验证（2026-12-08）**：
  - **鼠标平滑拖拽 + 实时 MAD 自检**：`Win32MouseDriver.drag_norm` + `tools/capture_region_map.py` 在中央安全区平滑拖拽（默认 `--drag-ratio 0.38`），全 Mock 验证 `LEFTDOWN -> MOVE(>=18) -> LEFTUP` 配对、拖拽中途失焦即时松开零粘滞、重复帧（`MAD=0.0 < 1.5`）触发 `pan_effective=False` 告警与差异帧（`MAD>20`）判定 `pan_effective=True`。
  - **跨区学习失锁节流与粗-精加速**：`OpenWorldVideoLearner` 新增 `lost_resync_interval=5` 节流与降采样粗筛 Top-1 区域，单测验证连续 20 帧 `LOST` 仅触发 `4` 次跨区全扫（减少 `80%` 冗余全图匹配）；`tools/learn_from_video.py` 默认 `--sample-fps 2.0` 并每 10% 向 stderr 输出进度/定位率/触碰数。
  - **多区域自动注册与干跑锁定实测**：`AutonomousCollectorApp` 自动扫描 `maps/` 注册全部有效区域（`firework_isles`、`miraland`、`star_sea`、`wishfield`），实跑 `python start_nav.py --dry-run --goal starlight_pursuit=3 --db data/nav.db --max-ticks 15` 自动切换至 `star_sea` 并成功锁定采集 `star_sea:starlight_pursuit:03f53d0c4c`（`collections_succeeded=1`，彻底消除 `NO_REACHABLE_TARGETS`）。
- **P6-05 轨道 A/B 与下集触碰吸收根因实测（2026-12-08）**：
  - **轨道 A（离线教程视频大地图帧提取）**：`tools/extract_map_from_video.py` 通过 `tests/images/map.png`（`True`）与 `tests/images/world.png`（`False`）真图门禁校验；实扫 `videos/` 下两集录像（`_上.mp4` `631` 抽样帧 + `_下.mp4` `610` 抽样帧，共 `1241` 帧，并以左下角金色缩放滑条与左上角「地图」标题双重独立复核）确认均为 **`0` 帧大地图界面**（UP 主剪辑版视频已剪除开图/切换传送点过程），未伪造任何底图。
  - **轨道 B（实机受控大地图自动抓图）**：`tools/capture_region_map.py` 绑定 `GameWindowLocator` + `Win32BitBltCapture` + `SafeInputExecutor` + `SafetyGuard(F12/End)`，全 Mock 单测验证无窗口、失焦、非大地图界面、F12 急停均 `0` 物理键鼠事件安全退出，2×2 蛇形抓图零粘滞；当前本机检测 `GameWindowLocator.locate()` 返回未运行游戏窗口（`found=false`）。
  - **下集录像 `contact_pickups_confirmed=0` 根因定量定位**：对 `videos/星光的追寻全地图收集跟跑教程_下.mp4` 按 `2 FPS`（`1219` 帧）跳过位姿门控单独运行 `CollectibleDetector` + `ContactPickupTracker`，实测检出 **`572` 帧含 `starlight_pursuit` 光球**、触发 **`184` 次裸触碰吸收事件**。证实 `P6-03` 中下集记录为 `0` 并非视觉检测或触碰算法失效，而是因为底图不匹配导致 `localized_frames == 0`（`anchor_pose is None`）被安全门控拦截。

## 9. 独立版与 Batch 1–4（8 P0 + 12 P1 + 4 P2）专项加固验证汇总（2026-12）

> 诚实性声明：以下均为**离线单测与全 Mock 仿真验证**结果；真实 Windows《无限暖暖》游戏客户端在线跑图与键鼠注入验收仍为 **`未验证（当前无运行中的游戏窗口）`**。

- **Batch 1 — 8 项 P0 阻断修复（`17976bb`）**：
  - 新增 `tests/test_p0_vision_map_fixes.py` 等 P0 回归用例，验证统一 manifest 原点/比例与 Unicode 读图、ROAD 审计 schema、`CRITICAL_LOST` 恢复隔离与同帧重同步去重、`CollectibleDetector` 材料过滤与 `v_score` 归一化、导航安全门控与 GUI 预检；全量离线回归 **`409/409` 通过**，AST 零禁用依赖。
- **Batch 2 — 8 项 P1 核心/视觉/安全/存储优化（`72c9db6`）**：
  - 覆盖视觉流式读帧与重同步优化、实机单调时钟/急停/多输入后端一致性、SQLite WAL 并发锁与空间边界查询回归单测，全部通过且 AST 零违规。
- **Batch 3 — 4 项 P1 桌面/标定/手册/日常优化（`0bf5c11`）**：
  - 覆盖桌面 Tk 潮汐性能/无活锁、标定中心（`tools/mark_flow.py`）UX 与模板冲突预览、星光追寻手册与朝夕心愿草稿回归单测；全量离线回归 **`467/467` 通过（`83.971s`，0 失败、0 挂起、AST 零禁用依赖）**。
- **Batch 4 — 4 项 P2 性能/契约/测试与仓库卫生（P2-1 ~ P2-4）**：
  - **P2-1（窗口缓存与契约）**：验证 `GameWindowLocator` 缓存快速路径、单次 `locate()` 抓帧、快速黑帧检测、`--regions` 接线、多区域 `WaypointGraph` 及 `core.contracts.TaskState is core.task.state_machine.TaskState`。
  - **P2-2（桌面取消/轮询与控制台并发安全）**：新增 `tests/test_p2_gui_stop_and_control.py`（6 项单测全绿），验证取消按钮即时反馈、队列状态合并、`<Destroy>` 定时器注销、多线程并发 `console/control.py` 原子写入与重试清理、有界 `console/data.py` 扫描与完整 `nav_runtime_v1` 字段解析、`eyelids.blink` 偏移校验。
  - **P2-3 / P2-4（测试提速、僵尸清理与仓库卫生）**：
    - `tests/test_routes.py` 清理 7 项空转僵尸用例与 2 项永久跳过，保留底图/传送塔校验并补充 `_manifest.json`、`pursuit.json`、`starlight_pursuit.html` 有效资产校验（**7/7 通过，0 跳过**）；
    - `tests/test_dataset_tools.py` `test_single_file_bypasses_dir_filter` 指向已追踪 `tests/images/world.png`（**58/58 通过，0 跳过**）；
    - `tests/test_full_hd.py` 临时 PNG 写入启用 `[cv2.IMWRITE_PNG_COMPRESSION, 1]` 无损加速与同帧编码复用，运行耗时由 `2.595s` 降至 **`1.435s`**（**3/3 通过，像素断言 100% 严格一致**）；
    - 移除孤立 `pytest.ini`，删除未追踪 `source.zip` 与 `gui-error.log`，更新 `.gitignore` 与 `.python-version`（`3.12`），`git status -s` 零本地数据/地图噪声。
