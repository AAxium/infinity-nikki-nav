# P0-02 参考项目调研与核心技术栈选型报告（TECH_STACK）

> 任务编号：`P0-02`  
> 调研方式：只读访问 4 个指定 GitHub 仓库（REST API + 源码目录树与原始文件核查），未克隆至本仓库、未复制任何第三方代码、未修改任何现有业务文件。

---

## 1. 四个开源参考项目源码与许可证调研对照表

| 项目 | 仓库与实测提交 | 主语言 | LICENSE（实测） | 关键源码路径佐证 | 核心机制与可借鉴设计思想 | 合规与技术风险提示 |
|---|---|---|---|---|---|---|
| **Whimbox**（奇想盒） | `nikkigallery/Whimbox`<br>`main@3f460e58d1`（可访问） | Python | **GPL-3.0** | `whimbox/map/detection/{bigmap.py,minimap.py,map_assets.py}`<br>`whimbox/map/{convert.py,position.py,track.py,mask/}`<br>`whimbox/view_and_move/{view.py,move.py}`<br>`whimbox/interaction/{capture.py,winsdk_capture.py,keyboard_listener.py}` | 1. 清晰拆分**小地图检测**与**大地图检测**，独立 `convert.py` 做坐标系换算、`mask/` 管理地图遮罩；<br>2. 视角转动（`view.py`）与角色平移（`move.py`）解耦；<br>3. 截屏层支持普通截屏与 WinSDK (WGC) 双实现。 | **GPL-3.0 强传染协议**：**仅可借鉴模块边界与设计思想，严禁复制代码**；其上层强依赖 LLM Agent 与静态 `WhimboxScripts`，不适用于本项目离线确定性动态规划。 |
| **Osprey** | `wazgf1f/osprey`<br>`main@c0b55b304d`（可访问） | Python | **MIT** | `src/osprey/capture/{base.py,gdi.py}`<br>`src/osprey/vision/{match.py,io.py}`<br>`src/osprey/input/win32.py`<br>`src/osprey/core/{engine.py,task.py,safety.py,context.py,plan.py,stats.py}` | 1. 极简无重型框架的纯 Python + Win32 架构：`capture/base.py` 抽象 + `gdi.py` (BitBlt) 抓帧；<br>2. `vision/match.py` 采用 FFT 加速模板匹配；<br>3. `input/win32.py` 纯 `SendInput` 注入；<br>4. `core/` 将执行引擎、安全守卫（`safety.py`）、上下文与统计彻底解耦。 | **MIT 宽松协议**（无传染风险，但本阶段仍坚持自主实现、不复制源码）；其模板匹配面向静态 UI 按钮，需扩展以支持游戏小地图连续位姿与旋转/缩放场景。 |
| **BetterGI** | `babalae/better-genshin-impact`<br>`refactor/20260930@ddd59dbd4e`（可访问） | C# (.NET) | **GPL-3.0** | `Fischless.GameCapture/{IGameCapture.cs,GameCaptureFactory.cs,BitBlt/,Graphics/,DwmSharedSurface/}`<br>`BetterGenshinImpact/GameTask/Common/Map/{Maps/MapManager.cs,Maps/Layer/,MiniMap/MiniMapPreprocessor.cs,MiniMap/MaskCalculator.cs}`<br>`BetterGenshinImpact/GameTask/AutoPathing/{PathExecutor.cs,Navigation.cs,TrapEscaper.cs}` | 1. `IGameCapture` 工厂抽象统一封装 BitBlt / WGC (`Graphics/`) / DwmSharedSurface；<br>2. `MapManager` + `Maps/Layer/` 支持多区域与分层地图管理；<br>3. `MiniMapPreprocessor` + `MaskCalculator` 先做圆形掩膜与预处理再匹配，降低 UI 边框干扰；<br>4. 独立 `TrapEscaper` 专门处理卡地形脱困。 | **GPL-3.0 强传染协议**：**仅可借鉴架构模式，严禁复制代码**；且 C#/.NET 技术栈与本项目 Python 生态不同，路径仍以静态 pathing 文件为主。 |
| **BGI-quest-scripts** | `Baisuyy/BGI-quest-scripts`<br>`main@5439da0797`（可访问） | JavaScript | **NONE（无 LICENSE 文件）** | `data/{anchor_plan.json,map_bounds.json,coverage.json,scene_overrides.json,quest_steps.json}`<br>`js/`（按章节/任务分目录）<br>`repo.json` | 1. `data/anchor_plan.json` 将路径段元信息（`file`、`map`、`first`、`nearest_anchor`、`nearest_gap`）与原始点列分离；<br>2. 用 `map_bounds.json`、`scene_overrides.json`、`coverage.json` 做数据边界校验与质量覆盖率管理。 | **极高合规风险（无 LICENSE = 默认全权利保留）**：**严禁复制任何脚本、JSON 或资源数据**；仅借鉴“地图边界/锚点规划元数据与路线段解耦”的数据建模思路。 |

---

## 2. 关键候选技术栈对比与选型结论

### 2.1 画面捕获（Capture）
| 方案 | 原理与延迟 | 无限暖暖 Windows 兼容性 | 依赖与风险 | 选型结论 |
|---|---|---|---|---|
| **Win32 `BitBlt`（窗口客户区）** | GDI 前台帧拷贝，1920×1080 约 8–15ms | **本机已实测稳定**（窗口化/无边框前台均可用；切窗失焦返回空） | 仅需已安装的 `pywin32` / `ctypes`，零新依赖 | **P1 默认主后端**（参考 Osprey `capture/base.py` 抽象接口） |
| **Windows Graphics Capture (WGC)** | WinRT GPU 合成捕获，2–6ms | 兼容无边框/窗口化，抗部分黑屏，但高版本 Win11 会出现黄框且需 WinRT 绑定 | 需新增 `windows-capture`（MIT）或 WinRT 封装 | **P1/P4 可选扩展后端**（预留 `CaptureBackend` 接口，按需审批后接入） |
| **DXGI Desktop Duplication** | 桌面全屏复制，延迟极低 | 独占桌面易受多屏/DPI 缩放与全屏切换重置影响 | 需额外 COM/D3D11 绑定 | **不采用**（维护成本高于收益） |
| **`PrintWindow`** | 向目标窗口发 `WM_PRINT` | 对 UE5 DirectX 渲染窗口常返回黑屏 | — | **明确拒绝** |

### 2.2 视觉定位（Vision Localization）
- **方案选型**：**圆形小地图预处理（去 UI 边框）+ 两阶段 OpenCV 匹配（常规局部 ROI 模板匹配 `TM_CCOEFF_NORMED` / 相位相关 + 丢失时 ORB/AKAZE 特征匹配重同步）+ 现有 `tasks/camera_motion.py` 仿射相对位移校验 + 卡尔曼/指数加权连续帧滤波**。
- **核心不变量**：
  - 绝不凭单张截图决定坐标；连续帧位移与 `camera_motion` 相对位移或最大步行速度矛盾时自动降级置信度。
  - 输出 4 级置信度（`HIGH / MEDIUM / LOW / LOST`）；低置信度立即减速或停车，**严禁伪造坐标或盲目移动**。

### 2.3 输入控制与权限隔离（Input）
| 方案 | 适用性评估 | 结论 |
|---|---|---|
| **Win32 `SendInput`（`ctypes` + 硬件扫描码 `KEYEVENTF_SCANCODE`）** | 原生兼容 UE5 DirectInput/RawInput；零第三方依赖（替代 LGPLv3 `pynput`）；配合 `KeyStateTracker` 在异常/急停时逐键抬起 | **采用（核心输入实现）** |
| **`PostMessage` 后台发键** | UE5 + 反作弊/焦点机制下极易被拦截或丢失持续按键状态 | **不采用** |
| **现有 `work/elevated_worker.py` + 计划任务** | 解决管理员权限游戏（UIPI）零 UAC 启动问题，已实机验证 | **保留并对接新 `nikki_nav` 入口** |

### 2.4 数据存储（Mapping & Resource）
- **SQLite（`data/nav.db`，标准库 `sqlite3`）**：存储动态状态——资源点实时状态（`available/depleted/unreachable`）、置信度、最后确认时间、历史失败/障碍热区（`hazard_cells`）、任务执行与动态重规划日志。
- **JSON（`data/maps/`、`data/resources/`、`data/tasks/`）**：存储静态可审阅配置——区域底图元数据、坐标变换矩阵与校准残差、传送点表、材料类型定义及数据导入导出快照。

### 2.5 双层动态路径规划（Planner）
> **硬性原则**：**明确拒绝「固定路线作为核心」**，且**严格分离「上层目标选择」与「下层 A* 寻路」**。
- **第一层（目标选择 `target_selector`）**：按目标材料、剩余数量、置信度筛选候选资源点，基于「预期采集收益 /（实际到达耗时 + 传送代价 + 地形风险 + 转弯惩罚）」做价值评分与局部序列优化（贪心 + 2-opt / Beam 启发式），动态决定下一目标。
- **第二层（实际寻路 `grid_planner`）**：在区域可通行网格与动态障碍热区上运行加权 **A***（跨区域连接图用 Dijkstra 评估传送切换），再做视线剪枝（Line-of-Sight Smoothing）生成平滑折线；遇障碍/失效/偏航由 `replanner` 即时重算。

### 2.6 闭环移动控制（Movement）
> **硬性原则**：**明确拒绝「纯固定按键时间导航」**。
- 采用 **PID 航向纠偏 + 路径跟随状态机（FSM）+ 偏航/卡死检测与脱困器**（借鉴 BetterGI `TrapEscaper` 思路与 Whimbox `view/move` 分离思路）：每帧根据实时小地图位姿与朝向误差动态调整视角转向与 WASD 方向，结合 `camera_motion` 检测零位移卡死并执行受控脱困或触发重规划。

---

## 3. 七大核心模块技术选型汇总与 P0-01 资产衔接

| 模块 | 推荐技术栈（均无需新增重型依赖） | 衔接 P0-01 现有独立资产 |
|---|---|---|
| **1. Vision** | `opencv-python` + `numpy`（小地图模板/特征匹配 + 4 级置信度 + 连续帧滤波） | 直接迁入 `tasks/dust_vision.py`（抗换装脚底定位、小地图朝向）与 `tasks/camera_motion.py`（仿射补偿）；`onnxocr` 降级为可选插件 |
| **2. Mapping** | `opencv-python` + `numpy` + `json`（多区域坐标变换、残差校验、可通行与障碍热区网格） | 升级 `map_frame.py`（HSV 掩膜与参考帧标定方法）与 `routes/_stations.json` |
| **3. Resource** | Python 标准库 `sqlite3` + `json`（材料类型、点位状态、置信度、更新时间与失败记录） | 从历史 `routes/P1–P8.json` 提取基准采集点作为初始验证种子（不绑定顺序） |
| **4. Planner** | 纯 Python + `numpy`（第一层收益-成本目标选择 + 第二层加权 A*/Dijkstra + 动态重规划） | 演进 `tasks/dust_path.py` 的 A* 网格雏形，废弃 `routes/P1–P8.json` 固定顺序依赖 |
| **5. Movement** | 纯 Python PID 航向控制 + FSM + 脱困器 + 单目标拾取隔离状态机 | 拆解并保留 `tasks/navigator.py` 中的 `SingleTargetPickupTracker` 与 `MapOpenPolicyConfig` |
| **6. Task** | 纯 Python 17 状态异步/轮询状态机 + 结构化事件流 | 保留 `console/`（Starlette + WebView2）消费状态流与展示动态路线；彻底移除 `DailyTask(BaseTask)` |
| **7. Input** | `pywin32`（窗口/BitBlt）+ `ctypes`（`SendInput` 扫描码 + `GetAsyncKeyState`） | 直接迁入 `tasks/safety_guard.py`（F12/End + 控制台急停 + 失焦熔断）并复用 `work/elevated_worker.py` |

---

## 4. 技术风险与缓解措施清单

| 风险项 | 影响 | 缓解措施 |
|---|---|---|
| **开源协议传染（GPL-3.0 / 无 LICENSE）** | 复制 Whimbox / BetterGI / BGI-quest-scripts 代码将导致协议违规 | 100% 自主编写 `nikki_nav/`，仅参考架构设计；依赖栈仅保留 Apache-2.0 / BSD / MIT / PSF 与标准库 |
| **小地图旋转/缩放或纯色水域误匹配** | 定位跳变导致偏航或错误规划 | 采用圆形去边掩膜 + 局部 ROI 窗口约束 + `camera_motion` 位移一致性门控；低置信度立即停车并触发受控大地图单次校核 |
| **UIPI 提权与前台独占限制** | 非提权进程按键无效；切窗易误输入 | 复用零 UAC 计划任务提权运行器；保持失焦即刻熔断与 `KeyStateTracker` 强制松键 |
| **动态地形高低差（如 V3.5 实测 P1 WP3/WP4 卡点）** | 直线寻路卡在围栏/峭壁处耗尽超时 | A* 网格叠加 `hazard_cells` 动态惩罚热区，连续卡死自动记录热区并触发重规划绕行或切换其他资源点 |
| **未校准地图坐标系误差放大** | 导航点与真实地形错位 | 强制要求每块区域先通过 ≥3 传送点仿射残差检验写入 `map_metadata.json`，未校验区域禁止自动导航 |
