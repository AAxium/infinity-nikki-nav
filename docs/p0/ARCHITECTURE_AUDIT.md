# P0-01 仓库全量只读架构审计报告（ARCHITECTURE_AUDIT）

> 任务编号：`P0-01`  
> 审计方式：100% 静态只读源码扫描（Git + Python AST + 正则检索），未修改任何既有源码，未假设历史 `ok-infinity-nikki` 结构。

---

## 1. 仓库元信息与可访问性验证

- **远程仓库**：`https://github.com/AAxium/infinity-nikki.git`（只读 `git ls-remote origin HEAD` 验证**可访问**）
- **当前分支**：`main`（追踪 `origin/main`）
- **当前提交**：`e62ef985eb3e76be967dd8909dd3e812712b8d82`（短哈希 `e62ef98`）
- **最近 10 次提交（`git log -n 10 --oneline`）**：
  ```text
  e62ef98 V3.5: 多路线 P1-P8 分批验证调度、路线间状态隔离与控制台安全急停集成
  1e71bab V3.4.1: 实现抗换装角色脚底定位与航位推算低频开图策略及专项单测
  6bee88f V3.4: 完成 P1 单条路线实机试跑适配、长近距步长分层与拾取前关地图修复
  670dbf8 完成 V3.4 单条路线受控试跑框架、参数定型配置与路线级安全熔断
  970ce52 V3.3.1 实机修复：放宽白天强光大结晶高光判据至 glints_223>=4
  5ee218d V3.3.1 实机修复：提权 worker 改无黑框执行并收紧非青绿换装回退遮罩
  2d3b15c V3.3.1 收口：俯视白天强光微尘补召回、修复置前阻塞并收紧单步默认时长至 0.35s
  634b41a V3.3.1：修复白天/暗夜微尘漏检与高空误锁，优化相机补偿耗时与采样节拍
  5c58453 修复 V3.3 实机观测与单点联调工具结束后 ok-script 后台线程阻塞退出问题
  6563de7 完成 V3.3 只读影子观测工具、硬编码安全熔断与单点受控联调框架
  ```
- **身份核实**：全局正则扫描 `ok_infinity_nikki` 命中 **0 次**，确认本仓库为独立演进的 `AAxium/infinity-nikki` 工程（当前已演进至 V3.5），并非历史 `ok-infinity-nikki` 模板。

---

## 2. 完整目录树（排除 `.git` / `__pycache__` / 缓存 / 图像大文件）

经 `git ls-files` 统计，仓库共追踪 **155 个文件**：

```text
infinity-nikki/
├── (root, 17 files)
│   ├── config.py                  # ok-script 任务注册与窗口/OCR/MCP 配置表
│   ├── launcher.py                # ok-script 启动壳（含窗口准备与进程互斥）
│   ├── start_gui.py / start_mcp.py# Qt GUI / MCP 开发入口（调用 launcher）
│   ├── map_frame.py               # 星海 960×495 参考帧、偏移换算与 HSV 可通行掩膜
│   ├── start_console.py / start_console_app.py / start_desktop.py # 独立控制台入口
│   ├── make_icon.py / make_shortcut.py # 桌面图标与快捷方式生成
│   ├── daily_plan.json            # 日常执行清单
│   ├── requirements.txt / requirements-lock.txt / .python-version
│   └── AGENTS.md / README.md / .gitignore
├── tasks/ (19 files)              # 核心业务、视觉算法、导航、安全熔断与日常任务
├── console/ (8 files)             # Starlette + 原生前端独立监控与急停控制台
├── tools/ (11 files)              # 数据集采集/标注/评测/回放、影子观测、单/多路线验证
├── routes/ (12 files)             # P1.json–P8.json、_stations.json、_manifest.json、_map-frame.png
├── configs/ (14 files)            # v34_nav_params.json 及 ok-script 运行期 JSON 配置
├── dataset/ (4 tracked files)     # splits.json、标注/清单元数据（不含大量图片）
├── tests/ (28 files)              # 18 个测试模块（247 项单测）+ 9 张实机识别夹具截图
├── work/ (35 files)               # 计划任务提权器（elevated_worker / run_job）与历史诊断脚本
├── docs/ (3 tracked files)        # 环境与运行手册、项目上下文交接、V3运行与风控操作说明
├── design-system/ (1 file)        # 星海控制台设计系统规范 MASTER.md
├── assets/ (2 files)              # 应用图标资源
└── .agents/ (1 file)              # 开发技能说明
```

---

## 3. 核心 Python 模块全量盘点（基于 AST 实际提取）

### 3.1 根目录核心模块
| 模块 | 行数 | 入口函数 / 类 | 核心职责 | OK-script 耦合 |
|---|---:|---|---|---|
| `config.py` | 39 | `config` dict | 注册 `onetime_tasks`/`trigger_tasks`、窗口匹配与 OCR/MCP 参数 | 弱耦合（配置结构属 ok-script） |
| `launcher.py` | 75 | `prepare`, `prepare_target`, `main` | 启动 `OK(config)`、绑定游戏窗口与单实例控制 | **强耦合**（`from ok import OK`） |
| `map_frame.py` | 128 | `to_frame`, `to_offset`, `load_stations`, `load_route`, `route_legs`, `station_for`, `walkable_mask` | 星海总览坐标系唯一真源与 HSV 水面/UI 不可通行掩膜 | **完全独立** |
| `start_desktop.py` | 237 | `ServerThread`, `run_desktop`, `run_browser_mode`, `free_port`, `main` | pywebview 桌面壳 + 内嵌 uvicorn 后台服务 | **完全独立** |

### 3.2 `tasks/` 核心模块（18 个 `.py`）
| 模块 | 行数 | 主要入口函数 / 类 | 核心职责 | OK-script 耦合 |
|---|---:|---|---|---|
| `tasks/dust_vision.py` | 641 | `estimate_player_feet`, `cluster_detections`, `detect_ground_targets`, `ground_candidates`, `minimap_heading`, `movement_direction` | 960×540 地面微尘/结晶视觉检测、抗换装脚底定位、小地图朝向角 | **完全独立** |
| `tasks/camera_motion.py` | 525 | `CameraMotionResult`, `estimate_camera_motion`, `compensate_affine_motion`, `predict_static_point`, `build_background_mask` | 2×3 仿射相机运动估计、退化判据与点位运动补偿 | **完全独立** |
| `tasks/safety_guard.py` | 424 | `V34NavParams`, `SafetyGuard`, `RouteSafetyGuard`, `trigger_console_emergency_stop`, `release_os_input_keys`, `make_hwnd_foreground_probe` | 硬编码安全上限、F12/End + 控制台急停、失焦/超时熔断、OS 键鼠释放与故障快照 | **完全独立** |
| `tasks/dust_path.py` | 115 | `terrain`, `walk_grid`, `clear_segment`, `image_route`, `draw_route` | 基于星海总览底图掩膜的网格 A* 寻路与路径绘制 | **完全独立** |
| `tasks/planner.py` | 34 | `fastest_plan` | 心愿组合最短耗时穷举规划 | **完全独立** |
| `tasks/navigator.py` | 1313 | `MapOpenPolicyConfig`, `MapOpenTelemetry`, `evaluate_map_open_decision`, `SingleTargetPickupTracker`, `Navigator` | 大地图传送、低频开图策略、单目标拾取隔离状态机、小地图朝向走路 | **弱耦合**（核心算法独立，运行时通过鸭子类型依赖 `task` 的截屏/OCR/键鼠方法） |
| `tasks/route_runner.py` | 796 | `load_route`, `plan_legs`, `write_v3_runtime_state`, `reset_route_execution_state`, `execute_single_route_trial`, `execute_multi_route_batch`, `RouteRunner` | V3.4/V3.5 单路线与多路线批次调度、状态隔离、实时遥测写入；底部 `RouteRunner` 继承 `DailyTask` | **强耦合（仅导入链）**（顶层导入 `DailyTask` 导致无 `ok` 时无法直接 import） |
| `tasks/daily_ui.py` | 352 | `classify`, `to_rel`, `DailyUI`, `DeviceUI` | 实测 UI 界面分类与按键映射；`DeviceUI` 封装 `DeviceManager` | **弱耦合**（`classify`/`COORDS` 独立；`DeviceUI` 依赖 `DeviceManager` 接口） |
| `tasks/daily.py` | 293 | `DailyTask(BaseTask)`, `Task` | 清日常主任务与 `BaseTask` 基类封装 | **强耦合**（`from ok import BaseTask`、`PynputInteraction`） |
| `tasks/stardust_route.py` | 439 | `player_arrow`, `map_overview`, `map_anchor`, `map_position`, `select_station`, `branch_route`, `Task` | 星海大地图箭头定位、锚点选择与分叉路线任务 | **强耦合**（继承 `DailyTask`；纯图像函数 `player_arrow` 可剥离） |
| `tasks/starlight.py` | 251 | `parse_card`, `inspect_starlight`, `reward_states`, `run_starlight`, `Task` | 星海拾光 6 张任务卡 OCR 解析与领奖 | **强耦合**（继承 `DailyTask`；`parse_card` 可剥离） |
| `tasks/story.py` | 176 | `dialogue_signature`, `choice_rows`, `StoryMixin`, `StoryTrigger(TriggerTask)`, `StoryRun` | 剧情/对话状态机推进 | **强耦合**（`from ok import TriggerTask`） |
| `tasks/calibrate.py` | 129 | `teal_candidates`, `label_centres`, `CalibrateMap` | 星海传送塔自动检测并写入 `routes/_stations.json` | **强耦合**（继承 `DailyTask`；视觉检测函数独立） |
| `tasks/stardust.py` | 91 | `collection_counts`, `dismiss_pickups`, `read_collection`, `Task` | 读取星海三档采集进度 | **强耦合**（继承 `DailyTask`） |
| `tasks/bubble_table.py`, `claim_today.py`, `exchange_visible.py`, `inspect_wishes.py` | 15–41 | `Task` | 单项日常子任务包装 | **强耦合**（继承 `DailyTask`） |

### 3.3 `console/` 与 `tools/` 核心模块
| 模块 | 行数 | 主要入口函数 / 类 | 核心职责 | OK-script 耦合 |
|---|---:|---|---|---|
| `console/server.py` | 219 | `app`, `api_snapshot`, `api_v3_status`, `api_v3_params`, `api_safety_emergency_stop`, `serve` | 本地回环 Starlette HTTP 服务与 CSRF 守卫 | **完全独立** |
| `console/data.py` | 570 | `snapshot`, `v3_runtime_status`, `v3_params`, `routes`, `stations`, `runs`, `latest_collection` | 只读磁盘数据聚合层 | **完全独立**（仅兼容读取 `logs/mcp/`） |
| `console/control.py` | 302 | `start`, `stop`, `emergency_stop`, `reset_emergency_stop`, `current` | 通过计划任务启停任务，联动 `safety_guard` 急停 | **弱耦合**（通过 `work/run_ok_task.py` 启停旧任务） |
| `tools/eval.py`, `annotate.py`, `preannotate.py`, `replay.py`, `seed_dataset.py` | 134–771 | `main`, `Annotator`, `run_legacy` | V3 数据集离线标注、评测门禁与回放 | **完全独立** |
| `tools/capture_dataset.py` | 329 | `build_runtime`, `attach_window`, `grab_once`, `main` | 实机只读采帧；被其他实机工具复用 `build_runtime()` | **强耦合**（`from ok import OK`） |
| `tools/shadow_observe.py`, `controlled_single_trial.py`, `route_trial.py`, `route_batch_verify.py` | 286–541 | `run_shadow_on_frames`, `run_controlled_trial`, `run_offline_simulation`, `LiveRouteTaskAdapter`, `main` | 离线仿真完全独立；实机模式借用 `capture_dataset.build_runtime()` 与 `DeviceUI` | **弱耦合**（仅实机入口借用 `OK` 截屏与键鼠） |
| `work/`（35 个文件） | 47–277 | `elevated_worker.py`, `run_job.py`, `setup_task.py`, `run_ok_task.py`, 22 个 `diag_*/verify_*` | 零 UAC 计划任务提权链路独立；22+ 诊断与任务启动脚本直接 `from ok import OK` | **提权器独立 / 诊断脚本强耦合** |

---

## 4. 现有数据流与调用关系

```text
[实机运行主链路（当前 V3.5）]
  tools/route_batch_verify.py (--mode live)
    ├─> tools/capture_dataset.build_runtime()  ──(强耦合)──> ok.OK / DeviceManager / ForegroundBitBlt / Pynput
    ├─> tasks/daily_ui.DeviceUI ──> tools/route_trial.LiveRouteTaskAdapter
    ├─> tasks/route_runner.execute_multi_route_batch()
    │     ├─> tasks/safety_guard.RouteSafetyGuard (F12/End + logs/control/emergency_stop.json + 前台检测)
    │     ├─> tasks/navigator.Navigator (大地图开图/传送 + 航位推算 + SingleTargetPickupTracker)
    │     │     ├─> tasks/dust_vision.py (脚底定位 / 地面微尘 / 小地图朝向)
    │     │     └─> tasks/camera_motion.py (2×3 仿射运动补偿)
    │     └─> 写入 logs/control/v3_runtime_state.json + logs/route_batch/*/batch_summary.json
    └─> console/server.py (只读轮询 v3_runtime_state.json；急停写 emergency_stop.json + OS 释放键鼠)
```

---

## 5. 可复用资产 vs 必须重写模块清单

### 可直接剥离复用（零 OK-script 依赖）
1. **感知核心**：`tasks/dust_vision.py`、`tasks/camera_motion.py`、`tasks/stardust_route.py::player_arrow`（剥离继承）。
2. **安全熔断**：`tasks/safety_guard.py`（已具备 F12/End、控制台急停、失焦熔断、OS 级键鼠释放与故障快照）。
3. **地图与离线寻路雏形**：`map_frame.py`（HSV 掩膜与参考帧标定方法）、`tasks/dust_path.py`（A* 网格雏形）。
4. **控制台与提权基础设施**：`console/` 全部模块、`start_desktop.py`、`work/elevated_worker.py`、`work/setup_task.py`。
5. **数据集评测体系**：`tools/eval.py`、`tools/annotate.py`、`tools/replay.py`、`dataset/splits.json`。

### 必须重写或彻底解耦的模块
1. **窗口捕获与输入层（替代 `ok.OK` / `DeviceManager` / `PynputInteraction`）**：消除 `ok-script` 非守护后台线程挂起问题，改为独立 Win32 BitBlt/WGC + `SendInput` 扫描码控制器。
2. **连续帧小地图定位层（当前缺失）**：现有系统依赖开大地图读角色箭头，必须新增基于小地图模板+特征匹配+连续帧置信度滤波的独立定位模块。
3. **多区域地图与资源数据库（替代固定 `routes/P1–P8.json` 耦合）**：将地图地形、传送点与资源点拆分为独立 SQLite + JSON 数据层。
4. **双层动态规划器（替代固定顺序航点）**：新增「第一层：资源点收益/成本选择」与「第二层：A* 避障与动态重规划」。
5. **闭环移动控制与 17 状态任务引擎（拆解 1313 行 `navigator.py` 与 `DailyTask` 继承链）**：彻底脱离 `BaseTask` / `TriggerTask`。
