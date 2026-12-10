# 项目当前状态（PROJECT_STATUS）

- **当前阶段**：`P6-10 已完成（多通道可切换输入后端 --input-backend、实机输入通道探针 tools/probe_input_channels.py、3 项实机稳定性修复与 --assist-mode 纯只读视觉领航全部验收通过）`
- **子任务进度**：
  - `P0`（`P0-01` / `P0-02` / `P0-03`）：**已审批通过** → [docs/p0/](./docs/p0/)
  - `P1`（`P1-01` ~ `P1-05` + `P1-VERIFY`）：**已正式验收签收**（34/34 P1 单测通过；多场景离线基准定位成功率 `100.0%`、平均位置误差 `0.367 px`、平均朝向误差 `0.065°`、安全停车率 `100.0%`）
  - `P2`（`P2-01` ~ `P2-04` + `P2-VERIFY`）：**已正式验收签收**（21/21 P2 单测通过；双向坐标变换误差 `< 2.4e-13 px`、7 类地形与动态障碍、SQLite WAL 持久化）
  - `P3`（`P3-01` ~ `P3-04` + `P3-VERIFY`）：**已正式验收签收**（17/17 P3 单测通过；多材料 L1+L2 规划均值 `1.339 ms`、资源效率 `0.2434` 产出/秒、传送省时 `78.0%`、7 类重规划 `100.0%`、滞回 0 震荡）
  - `P4`（`P4-01` ~ `P4-04` + `P4-VERIFY`）：**已正式验收签收**（17/17 P4 单测通过；路径到达率 `100.0%`、异常恢复 `100.0%`、安全释放率 `100.0%`、开图限流 `1` 次、单步均值 `0.0396 ms`）
  - `P5`（`P5-01` ~ `P5-04`）：**已完成离线全链路开发与基准验收**（16/16 P5 单测通过；十项核心指标离线 10/10 填充完整；端到端采集成功率 `100.0%`（6/6）、任务模拟总耗时 `13.1 s` / CPU `916.41 ms`、急停全键释放率 `100.0%`）
  - `P6-01` ~ `P6-09`：历史固定路线清理、全 6 区域双集视频学习（综合定位率 `57.64%`、222 节点、511 格走廊）、实机多尺度参数对齐、触碰采集模式与 `--probe-live` / `--focus-game`（29/29 单测通过；首次实机探针 `score=0.826`、`HIGH`、`locked_scale=0.14`）。
  - `P6-10`（多通道输入后端 + 输入通道探针 + 3 项稳定性修复 + `--assist-mode` 纯只读领航）：**已完成（11/11 新单测通过；新增 5 种可切换输入后端 `scancode`/`dev_compat`/`hwnd_msg`/`xinput`/`serial_hid`、64 位 `SendInput` `argtypes` 显式对齐、UE5 子视口 HWND 定位与 `tools/probe_input_channels.py` 像素 MAD 通道探针；同时包含收紧 `starlight_pursuit` 阈值与发现冷却、`REPLANNING` 失锁转 `RECOVERING_LOCALIZATION`、`--assist-mode` 零注入实时领航与 1 Hz 终端心跳）**
- **基线代码状态**：`core/`、`start_nav.py` 及全部独立工具（含 `tools/probe_input_channels.py`）对 `ok` / `pynput` / `PySide6` / `shiboken6` 零依赖；全量 392 项单测通过（`OK (skipped=13)`）。
- **当前下一步**：在管理员 PowerShell 中运行 `python tools/probe_input_channels.py` 探测当前游戏窗口生效的输入通道，或运行 `python start_nav.py --assist-mode --focus-game --goal starlight_pursuit=10 --region stoneville --db data/nav.db` 进行零注入实时视觉领航。
