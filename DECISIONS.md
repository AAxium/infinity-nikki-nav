# 架构决策记录（DECISIONS / ADR）

---

## ADR-001：彻底放弃 OK-script 作为核心运行框架
- **状态**：已采纳（P0）
- **背景**：P0-01 审计发现 `ok-script==3.0.5` 为自定义非 OSI 协议，强耦合 33 个文件，拉入重型 Qt/PySide6 与 LGPLv3 `pynput`，且其非守护后台线程导致 CLI/计划任务挂起，`BaseTask/TaskExecutor` 存在实机死锁风险。
- **决策**：新建独立核心包 `core/`，严禁导入 `ok`；采用渐进共存迁移策略，P1–P4 期间保持既有 `tasks/` 与 247 项单测不破坏，逐步将入口与控制台切接至 `core/`。
- **后果**：获得完全自主可控的生命周期、零非守护线程泄漏与更清晰的模块边界。

## ADR-002：采用纯 Win32 `BitBlt`（预留 WGC）+ `ctypes` `SendInput` 替代 `pynput`
- **状态**：已采纳（P0）
- **背景**：`pynput` 为 LGPLv3 且失焦静默失败；`PrintWindow` 对 UE5 黑屏；`PostMessage` 易被游戏焦点/反作弊机制拦截；本机 1920×1080 实测 `BitBlt` 稳定且零新依赖。
- **决策**：在 `core/input_ctrl/` 抽象 `CaptureBackend`（默认纯 Win32 `BitBlt`，预留 WGC 扩展点），输入统一采用 `ctypes` Win32 `SendInput`（硬件扫描码 `KEYEVENTF_SCANCODE`，并支持 `dev_compat`/`hwnd_msg`/`xinput`/`serial_hid` 后端）+ `KeyStateTracker` 强制松键，并通过管理员权限启动（`start_gui.py` / `make_shortcut.py --run-as-admin`）与 UIPI 权限前置检测保障输入送达。
- **后果**：消除 LGPL 依赖，保证 UE5 键鼠兼容性与异常 100% 释放按键。

## ADR-003：开源参考项目协议隔离策略
- **状态**：已采纳（P0）
- **背景**：P0-02 核查确认 `Whimbox` 与 `BetterGI` 为 **GPL-3.0**（强传染），`BGI-quest-scripts` **无 LICENSE 文件**（默认全权利保留），仅 `Osprey` 为 **MIT**。
- **决策**：严格执行净室自主实现——仅吸收上述项目的模块划分与算法思路，**严禁复制任何源码、脚本或数据文件**进入本仓库；本项目新引入依赖限定于标准库及 Apache-2.0 / BSD / MIT / PSF 许可生态。
- **后果**：彻底规避 GPL 传染与无授权版权风险。

## ADR-004：双层动态规划 + SQLite/JSON 双存储架构
- **状态**：已采纳（P0）
- **背景**：V3.5 实机 `P1.json` 试跑暴露固定路线在地形卡点时只能超时熔断；且路线顺序与地图数据耦合，无法按“材料 X 采集 N 个”动态调度。
- **决策**：
  1. 规划层严格分离「L1 资源目标选择（收益-成本综合评分）」与「L2 加权 A*/Dijkstra 实际寻路 + 视线平滑 + 动态重规划」；
  2. 存储层采用 **SQLite (`data/nav.db`)** 持久化动态资源状态、动态障碍热区与重规划日志，配合 **JSON (`data/maps/`, `data/resources/`, `data/tasks/`)** 存储静态可审阅配置与导入导出；
  3. 原 `routes/P1–P8.json` 降级为离线回放与种子夹具，剥离出核心导航主链路。
- **后果**：支持任意材料目标的动态选点、遇障碍/点位失效自动绕行与改线，且规划逻辑 100% 离线可测。

## ADR-005：独立 Tk 桌面、1080p 视觉标定与 P0/P1/P2 稳定性收口
- **状态**：已采纳（2026-12）
- **背景**：脱离旧框架后，桌面入口（`start_gui.py`）、1080p 视觉流（`start_flow.py`）、离线标定中心（`tools/mark_flow.py`）与 `core/` 主链路在多批次全仓库审计中暴露出跨区原点漂移、`CRITICAL_LOST` 锁死、Tk 主线程重绘卡顿、窗口重复枚举与指令信箱并发竞争等问题。
- **决策**：
  1. 统一以 `start_gui.py`（Tk）与线程安全的文件指令信箱（`console/control.py` + `console/data.py`）作为桌面交互与遥测通道，不再依赖已归档的 Web 控制台与外部提权脚本；
  2. 统一多区域 manifest 原点/比例与 `core/contracts.py` 单一权威 17 态 `TaskState` 契约，消除重复枚举与隐式默认值分叉；
  3. 保持所有本地运行产物（`data/nav.db*`、`data/learned_world.json`、本地补齐区域底图）与仓库解耦，确保工作区洁净与离线测试可复现。
- **后果**：全仓库核心/视觉/桌面/存储/测试达成 8 P0 + 12 P1 + 4 P2 闭环加固，保持对 `ok` / `pynput` / `PySide6` / `shiboken6` 零依赖。
