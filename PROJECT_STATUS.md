# 项目当前状态（PROJECT_STATUS）

> **当前开发重点**　星光的追寻。17 区已支持离线录像选区，纪念山地、花焰群岛遗迹区和花田民居已做跨录像对照并核对累计计数。下一步补齐乐佳朵街区末两枚、独立底图和国服实机标定。星海跑图暂停。见 [开发计划和验证命令](docs/pursuit_plan.md)。

> **朝夕心愿规划（2026-12-12）**　桌面和 start_daily.py 支持六项心愿录入、满奖组合与体力预算。只读规划，尚未接入游戏 OCR 或执行。

> **独立版与专项加固更新（2026-12-18）**　已完成独立 Tk 桌面入口（`start_gui.py`）、1080p 视觉流（`start_flow.py`）、朝夕心愿规划（`start_daily.py`）与离线标定中心（`tools/mark_flow.py`），并完成全仓库 4 个批次共 **24 项专项优化（8 P0 + 12 P1 + 4 P2）**。历史任务与旧测试归档于 `legacy/`，当前用法请看 `README.md`。

- **当前阶段**：`独立版 + Batch 1–4（8 P0 + 12 P1 + 4 P2）离线重构与稳定性加固全部收口；等待管理员权限实机游戏窗口在线联调`
- **子任务进度**：
  - `P0`（`P0-01` / `P0-02` / `P0-03`）：**已审批通过** → [docs/p0/](./docs/p0/)
  - `P1`（`P1-01` ~ `P1-05` + `P1-VERIFY`）：**已正式验收签收**（34/34 P1 单测通过；多场景离线基准定位成功率 `100.0%`、平均位置误差 `0.367 px`、平均朝向误差 `0.065°`、安全停车率 `100.0%`）
  - `P2`（`P2-01` ~ `P2-04` + `P2-VERIFY`）：**已正式验收签收**（21/21 P2 单测通过；双向坐标变换误差 `< 2.4e-13 px`、7 类地形与动态障碍、SQLite WAL 持久化）
  - `P3`（`P3-01` ~ `P3-04` + `P3-VERIFY`）：**已正式验收签收**（17/17 P3 单测通过；多材料 L1+L2 规划均值 `1.339 ms`、资源效率 `0.2434` 产出/秒、传送省时 `78.0%`、7 类重规划 `100.0%`、滞回 0 震荡）
  - `P4`（`P4-01` ~ `P4-04` + `P4-VERIFY`）：**已正式验收签收**（17/17 P4 单测通过；路径到达率 `100.0%`、异常恢复 `100.0%`、安全释放率 `100.0%`、开图限流 `1` 次、单步均值 `0.0396 ms`）
  - `P5`（`P5-01` ~ `P5-04`）：**已完成离线全链路开发与基准验收**（16/16 P5 单测通过；十项核心指标离线 10/10 填充完整；端到端采集成功率 `100.0%`（6/6）、任务模拟总耗时 `13.1 s` / CPU `916.41 ms`、急停全键释放率 `100.0%`）
  - `P6-01` ~ `P6-09`：历史固定路线清理、全 6 区域双集视频学习（综合定位率 `57.64%`、222 节点、511 格走廊）、实机多尺度参数对齐、触碰采集模式与 `--probe-live` / `--focus-game`（29/29 单测通过；首次实机探针 `score=0.826`、`HIGH`、`locked_scale=0.14`）。
  - `P6-10`（多通道输入后端 + 输入通道探针 + 3 项稳定性修复 + `--assist-mode` 纯只读领航）：**已完成（11/11 新单测通过；新增 5 种可切换输入后端 `scancode`/`dev_compat`/`hwnd_msg`/`xinput`/`serial_hid`、64 位 `SendInput` `argtypes` 显式对齐、UE5 子视口 HWND 定位与 `tools/probe_input_channels.py` 像素 MAD 通道探针；同时包含收紧 `starlight_pursuit` 阈值与发现冷却、`REPLANNING` 失锁转 `RECOVERING_LOCALIZATION`、`--assist-mode` 零注入实时领航与 1 Hz 终端心跳）**
  - `P6-12`（学习点位叠图可视化、离群假点审计与安全清洗工具）：**已完成（3/3 新单测通过；新增 `tools/visualize_learned_world.py`，导出 6 区域叠图与 `overview_6regions.png` 总览图，内置越界/孤立/重复/低纹理四类体检规则与 `--prune-dry-run` 默认只读/`--apply-prune` SQLite 原子备份清洗；已完成真实 `data/nav.db` 226 节点只读体检，检出 37 越界、107 孤立、15 疑似重复、118 低纹理，零写库）**
  - `P6-13`（运动遥测录制、PID 转向防过冲阻尼与 3 级卡死脱困升级）：**已完成（4/4 新单测通过；在 `configs/v34_nav_params.json` 暴露 `pid_damping_and_recovery` 参数并升级 `HeadingPIDController` 航向死区 `6.0°`/单步最大像素限幅 `90 px`/变化率平滑 `12°/步` 与 `55°` 原地先转后走；升级 `UnstuckRecoveryController` 为 3 级递进脱困（1 级跳跃观察 1.5s → 2 级后退 0.35s+侧移跳跃 0.6s → 3 级障碍写入+目标临时冷却+`FULL_TARGET_RESELECT`）；新增 `--trace-movement` JSONL 录制与 `tools/analyze_live_trace.py` 振荡率/有效奔跑占比分析工具）**
  - `独立版与标定中心（04a135b）`：**已完成**（独立 Tk 桌面 `start_gui.py`、1080p 视觉流 `start_flow.py`、朝夕心愿规划 `start_daily.py`、离线标定中心 `tools/mark_flow.py` 及数字识别/模板冲突预览）。
  - `Batch 1 — P0 阻断修复（17976bb，8/8 完成）`：**已验收提交**（修复导航安全/输入释放与步进死锁、多区域 manifest 原点/比例与 ROAD 审计 schema、视频学习 `CRITICAL_LOST` 永久锁死与同帧重复重同步、`CollectibleDetector` 材料遮蔽与 `v_score` 归一化、桌面 GUI 预检与单测阻塞）。
  - `Batch 2 — P1 核心/视觉/安全/存储优化（72c9db6，8/8 完成）`：**已验收提交**（视觉流式读帧与重同步加速、实机单调时钟/急停/多输入后端加固、SQLite WAL 并发锁与空间边界 SQL 查询优化）。
  - `Batch 3 — P1 界面/标定/手册/日常优化（0bf5c11，4/4 完成）`：**已验收提交**（修复桌面 Tk 海洋潮汐重绘活锁与性能、优化标定中心 `mark_flow.py` 交互体验、完善星光追寻手册与朝夕心愿草稿状态管理；全量 467/467 离线单测通过）。
  - `Batch 4 — P2 性能/契约/测试与仓库卫生（P2-1 ~ P2-4）`：**已完成待最终签收**（`GameWindowLocator` 句柄缓存与单次 `locate()` 抓帧、`--regions` 接线、多区域 `WaypointGraph` 与单一权威 `TaskState` 契约；桌面取消即时反馈/轮询合并、线程安全 `console/control.py`、有界 `console/data.py` 与 `eyelids.blink` 校验；清理 `test_routes.py` 僵尸测试与 `test_dataset_tools.py` 跳过、提速 `test_full_hd.py`、移除孤立 `pytest.ini`；补全 `.gitignore`、删除未追踪冗余文件、`.python-version` 对齐 `3.12` 并同步治理文档）。
- **基线代码状态**：`core/`、`console/`、`start_nav.py`、`start_gui.py`、`start_flow.py`、`start_daily.py` 及全部独立工具对 `ok` / `pynput` / `PySide6` / `shiboken6` 零依赖；离线全量回归 **0 失败**（Batch 3 实测 `467/467` 全绿，Batch 4 已清理历史跳过与僵尸用例并补充 P2 新单测）；实机在线跑动仍为 **未验证**。
- **当前下一步**：在管理员 PowerShell 中启动《无限暖暖》客户端，先以 `--probe-live` / `--assist-mode` 只读校验，再执行 5 分钟实机受控压测（`--input-backend scancode --focus-game --trace-movement`）并用 `tools/analyze_live_trace.py` 量化调参。
