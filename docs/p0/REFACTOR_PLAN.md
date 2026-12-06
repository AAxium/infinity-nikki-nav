# P0-03 新架构定稿与平滑迁移重构方案（REFACTOR_PLAN）

> 任务编号：`P0-03`  
> 基准输入：[ARCHITECTURE_AUDIT.md](./ARCHITECTURE_AUDIT.md)、[DEPENDENCY_REPORT.md](./DEPENDENCY_REPORT.md)、[TECH_STACK.md](./TECH_STACK.md)  
> 唯一事实来源（SSOT）：本文档与根目录 7 份治理文档共同定义 P1–P5 重构边界与验收契约。

---

## 1. 新目录拓扑规划与渐进共存边界

新系统统一构建于独立顶层包 `core/`（零 `ok-script` 导入），持久化数据统一收敛至 `data/`；迁移期间既有 `tasks/`、`tools/`、`console/`、`work/`、`routes/` 保持可运行且不破坏既有 247 项单元测试，按阶段完成平滑切换：

```text
infinity-nikki/
├── core/                           # 【新增】独立导航与动态采集核心包（零 OK-script 依赖）
│   ├── contracts.py                # 全局只读数据契约（FramePacket / PoseEstimate / PlannedPath 等）
│   ├── safety.py                   # 安全熔断核心（迁入 tasks/safety_guard.py：F12/End + 控制台急停 + 失焦）
│   ├── input_ctrl/                 # [Input] 窗口句柄、BitBlt/WGC 捕获抽象、ctypes SendInput + KeyStateTracker
│   ├── vision/                     # [Vision] 圆形小地图预处理、模板/特征双阶段定位、朝向、仿射校验、4 级置信度
│   ├── mapping/                    # [Mapping] 多区域坐标变换、残差校准校验、可通行网格与动态障碍热区
│   ├── resource/                   # [Resource] 材料类型、资源点生命周期状态（available/depleted/unreachable）
│   ├── storage/                    # [Storage] SQLite (data/nav.db) + JSON 静态配置/导入导出层
│   ├── planner/                    # [Planner] 第一层目标选择（收益-成本）+ 第二层加权 A*/Dijkstra + 动态重规划
│   ├── movement/                   # [Movement] PID 航向纠偏 + 路径跟随 FSM + 偏航/卡死脱困 + 单目标拾取隔离
│   └── task/                       # [Task] 17 状态动态采集任务引擎 + 采集确认 + 独立 CLI/控制台运行入口
├── data/                           # 【新增】地图、资源、动态路线与任务独立存储区
│   ├── nav.db                      # SQLite 动态状态库（资源点状态、障碍热区、重规划日志）
│   ├── maps/                       # map_metadata.json、terrain/、regions/
│   ├── resources/                  # resource_types.json、resource_points.json
│   ├── routes/                     # generated/（动态生成记录）、recorded/（历史固定路线归档）
│   └── tasks/                      # task_templates.json
├── console/                        # 【保留并演进】Starlette + WebView2 控制台，逐步切接 core/ 遥测与急停
├── tools/                          # 【保留并演进】离线评测 eval.py / annotate.py / replay.py 持续作为质量门禁
├── work/                           # 【保留提权器】复用 elevated_worker.py / setup_task.py，逐步淘汰 run_ok_task.py
├── tasks/                          # 【历史遗留区】P1–P4 保持兼容不破坏；P5 完成后仅留旧日常参考或归档
├── routes/P1–P8.json               # 【测试基准】降级为离线回放与种子采集点夹具，不再作为核心导航主链路
└── docs/p0/                        # P0 阶段唯一权威审计与设计档案
```

---

## 2. 七大模块职责与核心数据契约（Interface Contracts）

### 2.1 单向依赖拓扑（严禁循环依赖与大一统主脚本）

```text
Task ──> Planner ──> Mapping ──> Storage
  │         │           ▲
  │         └──> Resource ──> Storage
  ├──> Movement ──> Vision ──> Input_Ctrl ──> Safety
  │        │                      ▲
  │        └──────────────────────┘
  └──> Safety / Console Events
```

- `Input_Ctrl` 与 `Safety` 处于最底层，不依赖任何业务模块。
- `Vision` 只消费 `Input_Ctrl` 的帧与 `Mapping` 的底图元数据，不直接发键鼠、不做路径规划。
- `Mapping` 与 `Resource` 只通过 `Storage` 读写数据，严禁包含任何路线顺序或 UI 逻辑。
- `Planner` 严格拆分为**第一层目标选择**与**第二层 A* 寻路**，输入为地图/资源/当前位姿，输出为纯数据 `PlannedPath`，不直接驱动移动。
- `Movement` 只接收 `PlannedPath` 与实时 `PoseEstimate`，输出 `ControlCommand` 经 `Input_Ctrl` 执行，严禁修改资源数据库。

### 2.2 核心数据结构契约（`core/contracts.py`）

| 契约类型 | 生产者 → 消费者 | 关键字段 | 核心不变量 |
|---|---|---|---|
| `FramePacket` | `Input_Ctrl` → `Vision` | `frame_bgr`, `ts_monotonic`, `hwnd`, `client_rect`, `is_foreground`, `backend` | 非前台帧必须标注 `is_foreground=False` |
| `WorldCoord` | `Mapping` 全域共用 | `region_id`, `x`, `y`, `layer`, `coord_space` | 禁止屏幕/小地图/区域坐标隐式混算 |
| `PoseEstimate` | `Vision` → `Movement`/`Planner`/`Task` | `coord: WorldCoord\|None`, `heading_deg`, `confidence_level` (`HIGH/MEDIUM/LOW/LOST`), `score`, `motion_consistent`, `source` | `LOW/LOST` 时 `coord` 可为 `None`，严禁伪造坐标 |
| `RegionMap` | `Mapping` → `Vision`/`Planner` | `region_id`, `image_path`, `transform_matrix`, `calibration_rms_px`, `walkable_grid`, `hazard_grid`, `teleports` | 未通过 `calibration_rms_px` 校验禁止自动导航 |
| `ResourceNode` | `Resource` → `Planner`/`Task` | `node_id`, `material_type`, `coord`, `est_qty`, `status`, `confidence`, `source`, `last_verified_at` | 与固定路线彻底解耦，单点失效不影响其他点 |
| `TargetCandidate` | `Planner(L1)` → `Planner(L2)` | `node_id`, `coord`, `expected_yield`, `est_travel_s`, `terrain_risk`, `score`, `via_teleport_id` | 禁止仅按欧氏距离排序 |
| `PlannedPath` | `Planner(L2)` → `Movement`/`Task` | `plan_id`, `target_node_id`, `waypoints: list[WorldCoord]`, `total_cost`, `turn_count`, `replan_reason` | 动态生成，可随时因障碍/失效作废重算 |
| `ControlCommand` | `Movement` → `Input_Ctrl` | `move_vec`, `yaw_delta_deg`, `jump`, `interact_key`, `max_duration_s`, `reason` | 严禁无限持续按键，单步受 `Safety` 钳位 |
| `TaskState` | `Task` → `Console`/日志 | 10 主态（`IDLE`…`UPDATING_RESOURCES`）+ 7 异常态（`POSITION_LOST`…`TASK_FAILED`） | 每态明确定义进入/退出/超时/恢复动作 |

---

## 3. OK-script 三条耦合链剥离策略

| 耦合链（P0-01 审计定位） | 剥离与替换步骤 | 兼容保障 |
|---|---|---|
| **链 1：`launcher.py` / `tools/capture_dataset.py` / `work/run_ok_task.py`（`from ok import OK`）** | 1. P1 在 `core/input_ctrl/` 实现独立 Win32 `BitBlt` 捕获与 `SendInput` 扫描码控制器；<br>2. 新增 `core/task/runner.py` 作为 `work/elevated_worker.py` 的无 OK 调度目标；<br>3. `console/control.py` 支持双模式切换，待 P4/P5 验收后切换默认入口。 | 迁移期间 `launcher.py` 与旧 `work/` 保持不动，零破坏 |
| **链 2：`tasks/daily.py` 的 `DailyTask(BaseTask)` 与 `tasks/story.py` 的 `TriggerTask` 继承链** | 1. 将零耦合算法（`dust_vision.py`、`camera_motion.py`、`safety_guard.py`、`dust_path.py`、`map_frame.py`）封装/迁入 `core/`；<br>2. 新导航与动态采集完全在 `core/task/state_machine.py` 实现，不再继承 `DailyTask`；<br>3. `routes/P1–P8.json` 保留为离线回放基准与初始资源点种子，彻底剥离出核心导航主链路。 | 旧 `tasks/route_runner.py` 与既有单测在迁移期内维持通过 |
| **链 3：`tests/test_recognition.py`（`ok.test.TaskTestCase`）** | 新增测试全部放入 `tests/core/`，仅依赖 Python 标准库 + OpenCV/NumPy/SQLite；原 `tests/test_recognition.py` 待旧 `tasks/` 归档时替换为独立离线夹具测试。 | 全量回归无需依赖 `ok` 即可覆盖全部 `core/` 能力 |

---

## 4. P1–P5 分阶段里程碑与验收矩阵

| 阶段 | 核心目标 | 准入条件 | 准出验收标准与量化门禁 |
|---|---|---|---|
| **P1：独立视觉定位** | 去 OK 截屏 + 连续帧小地图定位 + 朝向 + 4 级置信度 | P0 审批通过 | 离线连续帧 + 实机走动测试：定位成功率 ≥90%、中位误差达标、注入偏离/遮挡 100% 检出并降级至 `LOW/LOST`，零 OK 导入 |
| **P2：地图与资源库** | 多区域坐标系校准 + 地形/障碍网格 + SQLite/JSON 资源库 | P1 验收通过 | 坐标双向变换与 ≥3 传送点残差检验通过；多材料资源点增删改查、状态更新与障碍热区持久化单测 100% 通过 |
| **P3：动态路线规划** | L1 收益-成本目标选择 + L2 加权 A*/平滑 + 动态重规划 | P2 验收通过 | 算法单测全覆盖：A 点为空自动改走 D、障碍阻断绕行、目标数变化重算、拒绝仅按直线最近选点；单次规划耗时可控 |
| **P4：实时闭环导航** | PID 航向纠偏 + 路径跟随 FSM + 脱困 + 急停 + 控制台联动 | P3 验收通过 | 实机平坦/障碍/偏航/丢定位场景连续导航验收通过；大地图打开次数较 V3.5 显著下降；F12/控制台急停 100% 立即松键 |
| **P5：动态自动采集** | 17 状态采集任务引擎 + 资源识别/采集确认 + 状态回写 | P4 验收通过 | 实机完成多点动态采集任务（无固定顺序、含点位失效重规划），输出十项指标实测报告与完整截图/日志证据 |

---

## 5. P1 阶段详细任务拆解（P1-01 至 P1-05）

| 任务编号 | 任务名称 | 核心交付内容 | 验收标准 |
|---|---|---|---|
| **P1-01** | `Input_Ctrl` 独立窗口捕获层与 `BitBlt` 后端 | `core/contracts.py`、`core/safety.py`（复用 `safety_guard.py`）、`core/input_ctrl/{window.py,capture.py}`（`CaptureBackend` 抽象 + 纯 Win32 `BitBlt` 实现，严禁 `MoveWindow`） | 零 `ok` 导入；实机 1920×1080 稳定采帧（≥15 FPS / 延迟日志可查），失焦自动标记 `is_foreground=False` |
| **P1-02** | 圆形小地图裁剪、去边预处理与朝向估计 | `core/vision/{minimap_preprocess.py,heading.py}`（圆形去 UI 边框掩膜 + 迁入 `dust_vision.minimap_heading`） | 离线夹具 + 实机截图上稳定提取小地图 ROI 与朝向角，无 UI 边框污染 |
| **P1-03** | 两阶段小地图连续帧定位器（融合 `camera_motion.py`） | `core/vision/{camera_motion.py,minimap_locator.py}`（局部 ROI 模板匹配 + 丢失时 ORB/AKAZE 重同步 + 仿射位移一致性校验 + 连续帧滤波） | 连续帧序列稳定输出平滑坐标，拒绝单帧跳变；不依赖单张截图定死位置 |
| **P1-04** | 4 级定位置信度与定位丢失恢复状态机 | `core/vision/confidence.py`（`HIGH/MEDIUM/LOW/LOST` 判定、减速/停车信号、受控大地图单次校核触发接口） | 注入黑屏/遮挡/剧烈跳变时 100% 触发 `LOW/LOST` 停车信号，绝不伪造坐标 |
| **P1-05** | P1 离线基准与实机走动回放验收 | `tests/test_p1_vision_localization.py` + 扩展/复用 `tools/eval.py` 指标输出 + 实机只读走动录帧回放报告 | 单测全部通过；输出真实截图/连续帧定位成功率、误差分布、丢定位检出率至 `TEST_REPORT.md` |
