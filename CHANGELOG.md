# 变更日志（CHANGELOG）

## [Batch 4 / P2] 2026-12 — 窗口缓存/契约统一、桌面线程安全、测试提速与仓库卫生收口

### 性能、契约与交互优化
- **P2-1（窗口/抓帧开销与契约统一）**：`core/input_ctrl/{window.py,capture.py}` 新增 `hwnd` 缓存快速路径、避免重复 `_matches_process()` 并显式记录 `AccessDenied`，`capture(window_info=...)` 支持复用已定位窗口并采用降采样/归一化黑帧校验；`core/app.py`、`start_flow.py`、`start_nav.py` 与 `core/planner/pipeline.py` 减少每帧重复 `locate()`、接入 `--regions` 与多区域 `WaypointGraph`；`core/contracts.py` 与 `core/task/state_machine.py` 统一为单一权威 17 态 `TaskState` 枚举。
- **P2-2（桌面取消/轮询与控制台并发安全）**：`start_gui.py` 新增 `request_cancel()` 即时禁用取消按钮与状态反馈、会话启动前早期停止检测、单帧队列状态合并及 `<Destroy>` 定时器注销；`console/control.py` 引入 `RLock`、唯一临时文件与 Windows 原子替换重试清理；`console/data.py` 改为有界 `os.scandir` 并对齐完整 `nav_runtime_v1` 遥测字段；`console/eyelids.py` 校验 `offset` 元组长度。

### 测试清理与仓库卫生
- **P2-3（测试提速与僵尸清理）**：`tests/test_routes.py` 清理 7 项空转僵尸测试与 2 项永久跳过，保留底图/传送塔校验并新增 `routes/_manifest.json`、`routes/pursuit.json` 与 `routes/starlight_pursuit.html` 有效资产校验；`tests/test_dataset_tools.py` 指向已追踪 `tests/images/world.png` 消除跳过；`tests/test_full_hd.py` 采用无损快速 PNG 写入（`IMWRITE_PNG_COMPRESSION=1`）与重复合成帧复用，大幅缩短单测耗时；移除无引用孤立 `pytest.ini`。
- **P2-4（`.gitignore`、冗余清理与文档同步）**：`.gitignore` 新增本地运行产出忽略（`/data/learned_world.json`、本地补齐区域底图、`source.zip`、`gui-error.log`，保持 `maps/star_sea/` 与 `maps/wishfield/` 受追踪）；删除未追踪 `source.zip`（23.4 MB）与空 `gui-error.log`；`.python-version` 对齐 `3.12`；修复 `PROJECT_CONTEXT.md` 本机绝对路径并同步更新 `PROJECT_STATUS.md`、`ARCHITECTURE.md`、`DECISIONS.md`、`TEST_REPORT.md` 与 `CHANGELOG.md`。

## [Batch 3 / P1-GUI] 2026-12（`0bf5c11`）— 桌面潮汐性能、标定中心 UX、追寻手册与朝夕心愿草稿优化

### 修复与增强
- `start_gui.py`、`console/eyelids.py`：修复桌面海洋潮汐背景动画活锁与重绘性能瓶颈，降低 UI 主线程开销。
- `tools/mark_flow.py`、`tasks/visual_flow.py`、`tasks/daily_plan.py`、`routes/starlight_pursuit.html`：优化离线视觉标定中心交互、模板冲突提示、星光追寻手册展示与朝夕心愿草稿持久化体验；全量离线回归 467/467 通过。

## [Batch 2 / P1-Core] 2026-12（`72c9db6`）— 视觉流式优化、实机时钟/安全/输入后端与 SQLite 锁加固

### 修复与增强
- `core/vision/`：优化视频流式处理、跨区重同步与模板匹配性能。
- `core/input_ctrl/`、`core/safety.py`、`core/movement/`、`core/task/`、`core/app.py`：加固实机单调时钟、急停响应与多输入后端一致性。
- `core/storage/`、`core/resource/`：加固 SQLite WAL 并发锁管理并引入 SQL 空间边界检索与来源升级逻辑。

## [Batch 1 / P0] 2026-12（`17976bb`）— 修复全部 8 项 P0 导航、视觉、坐标系与 GUI 阻断缺陷

### 修复
- 统一多区域 manifest 原点/比例解析与 Unicode 安全读图（`core/mapping/region.py`、`core/vision/minimap_locator.py`、`tools/learn_from_video.py`），修复 `tools/visualize_learned_world.py` ROAD 走廊 schema 读取与 `video_learner.py` 按区落盘。
- 修复视频学习 `CRITICAL_LOST` 永久锁死与 `VisionPipeline` 同帧重复重同步；修复 `CollectibleDetector` 材料遮蔽与 `v_score` 高阈值归一化 ceiling。
- 修复核心导航/移动/任务安全阻断与桌面 GUI 预检测试问题；全量离线回归 409/409 通过。

## [Standalone Calibration] 2026-12（`04a135b`）— 独立版桌面、1080p 视觉流与离线标定中心

### 新增
- 完成默认安装与入口去旧框架独立化（`start_gui.py`、`start_flow.py`、`start_daily.py`），新增离线视觉标定中心（`tools/mark_flow.py`）、数字识别（`core/vision/digit_reader.py`）与模板冲突预览。

## [P6-13] 2026-12 — 运动遥测录制、PID 转向防过冲阻尼与 3 级卡死脱困升级

### 新增与增强
- `configs/v34_nav_params.json`、`core/movement/pid.py`、`core/app.py`：新增 `pid_damping_and_recovery` 可调参数区与 `load_pid_damping_params`；`HeadingPIDController` 新增变化率限幅（`max_slew_rate_deg_per_step`）与单步最大转向像素限幅（`max_steer_dx` / `pixels_per_deg`），实机模式默认启用 `6.0°` 航向死区、`90 px` 限幅、`12°/步` 阻尼平滑与 `55°` 大偏角原地先转后走门控。
- `core/movement/recovery.py`、`core/movement/controller.py`：新增 `staged_3tier_mode` 3 级递进脱困（1 级 `W`+单次 `Space` 观察 `1.5s` → 2 级松 `W` 后退 `S` `0.35s` + 侧移 `A/D` `0.6s` 配合跳跃与视角微偏 → 3 级障碍写入 + 目标临时冷却 + `FULL_TARGET_RESELECT` 换点），全流程受 `SafetyGuard` 托管；保留原有默认配置兼容 P4 全部单测。
- `core/task/engine.py`、`core/app.py`、`start_nav.py`、`tools/analyze_live_trace.py`：新增 `--trace-movement` 轻量运动控制 JSONL 录制（默认写入 `cache/live_traces/trace_<timestamp>.jsonl`，单文件体积受限）与只读分析脚本 `tools/analyze_live_trace.py`（输出航向误差、转向翻转频率、有效奔跑占比、卡死脱困次数与平均单点采集耗时）。
- `tests/test_p6_13_pid_damping_and_stuck_recovery.py`：4 项单测（AST 零依赖、PID 死区/限幅/slew-rate/大偏角原地转向、3 级卡死脱困递进与 `F12` 急停零粘滞、遥测录制与分析校验）；全量 399 项单测 100% 通过。

## [P6-12] 2026-12 — 学习点位叠图可视化、四类离群假点审计与安全清洗工具

### 新增与增强
- `tools/visualize_learned_world.py`：新增只读叠图可视化与异常审计工具，支持读取 `data/nav.db`（兼容 `data/learned_world.json` 回退）与各区域底图/`_manifest.json`，通过 `CoordinateTransform` 投影绘制半透明青色 `ROAD` 走廊与分级着色节点（绿=高置信多次观测、黄=单次/低观测、红=异常标记）及短 ID，导出 `cache/map_audit/<region>_overlay.png`、`overview_6regions.png` 与 `audit_report.json`；内置 `out_of_bounds`、`isolated_from_road`、`near_duplicate`、`low_texture_surface` 四类体检规则，默认 `--prune-dry-run` 只读，显式 `--apply-prune` 时先使用 SQLite 原子备份至 `nav.db.bak.<timestamp>` 再清洗并同步 `learned_world.json`。
- `tests/test_p6_12_world_audit_and_visualization.py`：3 项单测（AST 零禁用依赖、投影与四类异常检出、dry-run 零写库与 apply-prune 先备份再清洗）；全量 395 项单测 100% 通过。

## [P6-10] 2026-12 — 多通道输入后端（`--input-backend`）、实机输入探针、3 项稳定性修复与纯只读视觉领航模式（`--assist-mode`）

### 修复与新增
- `core/input_ctrl/{keyboard.py,window.py,serial_hid.py,__init__.py}`、`core/app.py`、`start_nav.py`：显式绑定 64 位 `user32.SendInput` `argtypes`/`restype`，新增 `find_viewport_hwnd` 与 5 种可切换输入后端（`--input-backend scancode|dev_compat|hwnd_msg|xinput|serial_hid`、`--serial-port`）：其中 `dev_compat` 同时填充 `wVk` + `MapVirtualKeyW` `wScan`，`hwnd_msg` 向 UE5 子视口投递带扫描码 `lParam` 的窗口消息，`xinput` 可选支持 `vgamepad` 并在未安装时优雅降级，`serial_hid` 预留外接 RP2040/Arduino USB HID 串口协议；全部后端受 `SafetyGuard`（`F12`/`End` 急停全释放）保护。
- `tools/probe_input_channels.py`：新增实机输入通道自动探测工具，依次以受控 0.35s `W` + 视角微调结合操作前后画面像素 MAD 自动判定有效通道，无窗口/失焦/急停时严格零输入安全退出。
- `configs/collectible_profiles.json`、`core/task/engine.py`：收紧 `starlight_pursuit` 在线视觉特征阈值（`hsv_low=[10,18,232]`, `hsv_high=[95,72,255]`, `area=40..1400`, `min_v_peak=242`），并在 `CollectionTaskEngine` 中新增沿途发现冷却（`discovery_cooldown_sec`）、空间去重集合与高置信度门控，彻底消除暖色背景误发现刷屏。
- `core/task/state_machine.py`、`core/task/engine.py`：允许 `REPLANNING` 与 `PLANNING_TARGET` 在遇单帧/短时 `pose=None` 时转入 `RECOVERING_LOCALIZATION` 尝试恢复，仅当连续失锁同时超过 `max_lost_frames=30` 且 `max_lost_sec=5.0` 时才安全退出，修复 `missing_pose_for_replan` 过早中断问题。
- `core/task/engine.py`、`core/task/collector.py`、`core/app.py`、`start_nav.py`：新增纯只读实机视觉领航模式 `--assist-mode`（空操作 `SendInput` 物理级零键鼠注入、实时计算 `compute_assist_guidance` 相对偏转角 `turn_deg` / 中文方向提示 `turn_hint` / 剩余距离 `target_distance`、手动靠近自动触碰销点并切下一点、同步写入 `nav_runtime_v1` 遥测），并新增 1 Hz 结构化终端心跳日志 `format_heartbeat_line`。
- `tests/test_p6_10_read_only_assist_and_stability.py`、`tests/test_p6_10_input_bypass_and_stability.py`：共 11 项新单测（AST 零依赖、5 种输入后端与急停全释放、通道探针 Mock、`REPLANNING` 失锁恢复、暖色干扰防误检、`--assist-mode` 零输入指引/触碰销点/1Hz 心跳）；全量 392 项单测 100% 通过。

## [P6-09] 2026-12 — 实机运行时多尺度底图参数对齐、触碰采集模式与 `--probe-live` 零输入探针

### 新增与增强
- `configs/collectible_profiles.json`、`core/task/collector.py`、`core/task/engine.py`：为 `starlight_pursuit` 新增 `"interaction_mode": "contact"` 标记；`CollectionInteractor` 新增 `load_interaction_modes_from_json` 与 `contact` 触碰吸收/近距抵达自动确认模式（零 `F` 键发送，直接回写 `COLLECTED_COOLDOWN`），并完整保留 `stardust` 等普通材料的 `F` 键交互逻辑。
- `core/app.py`、`start_nav.py`：新增 `_build_vision_pipeline_for_region`（对全景底图或自适应配置自动启用 `auto_detect_circle=True`、`multiscale_enabled=True`、`min_multiscale_tpl_px=14` 与 `0.14x–1.0x` 多尺度，与视频学习器完全对齐）；修复 `has_game_window()` 使用 `locate()`；新增 `focus_game_window()` 与 `--focus-game` Win32 自动前置切窗参数；新增 `probe_live_localization()` 与 `--probe-live` 零盲发实机定位自检探针。
- `tests/test_p6_09_live_runtime_alignment.py`：5 项单测（AST 零依赖、1024px 全景底图实机管线多尺度探针、`starlight_pursuit` 触碰模式零按键确认 + `stardust` 按键模式保留、`--probe-live` 与 `--focus-game` CLI 冒烟）；全量 381 项单测 100% 通过。

## [P6-08] 2026-12 — 多尺度异构底图粗筛修复、精搜模板门禁校准与全 6 区域重跑突破

### 新增与增强
- `core/vision/video_learner.py`：修复 `_build_coarse_region_maps` 底图属性读取（`map_gray`）与自适应尺度策略（`<=1280px` 全景图保持 `1.0x`，更大图 `0.5x`）；将 `_rank_regions_coarse` 升级为覆盖低倍率全景与常规倍率的多尺度异构粗筛并返回 **Top-2** 候选区域；新增重同步区域粘性优先与每段视频开始前状态重置。
- `core/vision/minimap_locator.py`、`tools/learn_from_video.py`：新增 `locked_scale` 只读属性，允许 B3 多尺度精搜在 B2 弱命中（`< high_conf_score`）时择优覆盖并锁定尺度；视频学习工具校准多尺度列表为 `(0.14, 0.16, 0.20, 0.26, 0.34, 0.48, 0.70, 1.0)` 且 `min_multiscale_tpl_px=14`（`LocatorConfig` 默认 `24` 保持既有单测零回归）。
- `tests/test_p6_08_multiscale_coarse_ranking.py`：2 项单测（AST 零禁用依赖门禁、1024px 全景低倍率与 1920px 常规图混排 Top-2 粗筛及 `0.20x` 连续锁定跟踪）；全量 376 项单测 100% 通过。
- 全 6 区域双集录像实跑结果：上集定位率 `3.57% -> 56.58%`、下集 `0.00% -> 58.74%`、综合定位率 `57.64%`（`1430/2481` 帧），落库 **`222` 个 `starlight_pursuit` 节点**与 **`511` 格 `ROAD` 走廊**。

## [P6-07] 2026-12 — 鼠标左键拖拽抓图升级、跨区视频学习提速与主程序多区域加载打通

### 新增与增强
- `core/input_ctrl/mouse.py`、`tools/capture_region_map.py`：新增 `mouse_down` / `mouse_up` / `drag_norm`（纯 Win32 `SendInput` 平滑插值拖拽，`try/finally` 保证中途急停或失焦零粘滞）；将大地图平移由 `WASD` 升级为中央安全区鼠标左键拖拽（支持 `--grid 2x2`/`3x3`、`--drag-ratio 0.38`），每步实时计算相邻画面 MAD 并在 `MAD < 1.5` 时标记 `pan_effective=False` 与明确告警。
- `core/vision/video_learner.py`、`tools/learn_from_video.py`：新增连续 `LOST` 跨区重同步节流（`lost_resync_interval=5`）、多区域降采样缩略图粗-精两级筛选加速、`cap.grab()` 跳帧优化、每 10% 抽帧 stderr 进度日志，并将 `learn_from_video.py` 默认抽帧率调整为 `--sample-fps 2.0`。
- `core/app.py`、`start_nav.py`：`AutonomousCollectorApp` 启动时优先注册显式 `map_dir` 并自动扫描 `maps/` 下全部有效区域注册进 `RegionRegistry`；全量导入 `learned_world.json` 多区域节点；`start_nav.py` 新增可选 `--region`（默认留空自动选择目标材料节点最多的区域），彻底解决跨区干跑 `NO_REACHABLE_TARGETS`。
- `tests/test_p6_07_drag_capture_and_multiregion_runtime.py`：4 项单测（AST 零禁用依赖门禁、鼠标左键平滑拖拽+MAD自检+失焦零粘滞、连续 20 帧 `LOST` 节流至 4 次、多区域自动注册与 `star_sea` 干跑锁定）；全量 374 项单测 100% 通过。

## [P6-05] 2026-12 — 视频大地图帧离线提取、实机受控大地图自动抓图与下集触碰吸收根因排查

### 新增与增强
- `.gitignore`：新增 `maps/raw/` 忽略规则，防止原始未拼接大地图切片污染仓库。
- `tools/extract_map_from_video.py`：实现纯离线大地图帧自动提取工具（`is_full_map_screen` / `extract_map_frames_from_videos`），融合左上角圆形小地图排斥、右上角大世界 HUD 图标栏排斥、左下角大地图金色缩放滑条正向 UI 签名、清晰度/色彩/边缘纹理过滤与帧间去重，并支持按视频时间段自动归类至 `maps/raw/{miraland,firework_isles}/` 及输出 `cache/map_extract_diag/` 诊断缩略图。
- `tools/capture_region_map.py`：基于 `core/input_ctrl/` 与 `core/safety.py` 实现实机受控大地图网格自动平移抓图工具（`parse_grid_spec` / `capture_region_map_grid`），严格前置校验窗口存在、前台焦点、当前处于大地图界面与 `F12`/`End` 物理急停，任意异常立即 `release_all()` 安全退出且绝不盲发键鼠。
- `tests/test_p6_05_map_acquisition.py`：3 项单测（AST 零禁用依赖门禁、合成视频提取+真实 `map.png`/`world.png` 判定精度、全 Mock 受控抓图安全阻断与 2×2 网格零粘滞）；全量 370 项单测 100% 通过。
- 实测结论：轨道 A 实扫两集教程视频（1241 帧，双重特征复核）确认含 `0` 帧大地图界面；定量查明下集 `contact_pickups_confirmed=0` 根因系 `localized_frames==0` 位姿安全门控拦截（裸检测 `572` 帧光球 / `184` 次触碰触发）。

## [P6-04] 2026-12 — 多区域地图归档、大地图截图自动裁边拼接与跨区域视频学习

### 新增与增强
- `maps/star_sea/`：将星海底图资产（`_map-frame.png` / `_manifest.json` / `_stations.json`）规范归档至 `maps/star_sea/`，并保留 `maps/wishfield/` 软回退兼容。
- `tools/build_region_map.py`：实现大地图全屏截图自动裁除左右/上下 UI 栏（`crop_map_ui`）与多张重叠截图 ORB 平移估计 + 相位相关回退羽化无缝拼接工具（`stitch_region_map_images` / `build_region_map`），自动生成 `_map-frame.png`、`_manifest.json` 与 `_stations.json` 模板。
- `core/vision/video_learner.py`、`tools/learn_from_video.py`、`start_nav.py`：新增 `region_pipelines` / `region_terrains` 多区域自动重同步择优切换机制与 `--regions` / `--maps-root` 参数，默认对齐实测小地图圆心 `(90.1, 82.0), r=51` 并启用多尺度匹配，支持同一集视频跨海切换区域并分别落库与累积各自 `ROAD` 走廊。
- `tests/test_p6_04_multiregion_map_builder.py`：4 项单测（AST 零依赖、`maps/star_sea/` 归档、3 张带 UI 重叠大地图截图自动拼接、`miraland -> firework_isles` 跨区域自动切换归属）。

## [P6-03] 2026-12 — 任意分辨率自适应、小地图圆环定心/多尺度匹配与无 F 提示触碰吸收采集

### 新增与增强
- `core/vision/frame_normalizer.py`：实现 `FrameNormalizer`（`FrameNormalizerConfig` / `NormalizedFrameResult`），支持标准 `960×540` 快速直通、自动信箱黑边裁剪、等比高度归一化（`H -> 540`，兼容 `16:9` / `16:10` / `21:9` / `4:3`）与双向坐标换算。
- `core/vision/minimap_preprocess.py` / `core/vision/minimap_locator.py`：新增 `MinimapConfig.auto_detect_circle`（HoughCircles 平滑自适应圆心与半径，消除 `+22 px` 偏移）与 `LocatorConfig.multiscale_enabled`（带最小模板尺寸门禁的多尺度模板匹配重同步）；保持默认开关 `False` 确保 P1 既有 34 项单测零退化。
- `core/input_ctrl/mouse.py`：`norm_to_screen` 与 `click_at_norm` 增量支持 `ref_size` 参考画幅参数。
- `configs/collectible_profiles.json`、`core/vision/collectible_detector.py`、`core/vision/video_learner.py`、`tools/learn_from_video.py`：基于真机教程录像采样校准 `starlight_pursuit` 四芒星光球暖金白 HSV，新增 `ContactPickupTracker`（`ContactPickupSignal`）支持无 `F` 键提示的触碰吸收事件检测与入库。
- `tests/test_p6_03_arbitrary_resolution_and_contact_pickup.py`：4 项单测（AST 零依赖、任意分辨率/黑边/鼠标画幅、偏移圆环定心与 0.70x 多尺度重同步、无 F 提示触碰吸收闭环）；全量 363 项单测 100% 通过。

## [P6-02-FIX] 2026-12 — 光流掩膜索引边界越界修复

### 修复
- `core/vision/camera_motion.py`：在索引 `valid_mask[ys, xs]` 前新增 `np.isfinite` 与四舍五入后离散坐标严格边界校验 `(0 <= xs < mw) & (0 <= ys < mh)`，越界与非有限特征点直接丢弃（不使用 `np.clip`），彻底修复真实视频边缘特征点（如 `y = 105.9` 四舍五入为 `106`）导致的 `IndexError`。
- `tests/test_p6_02_multi_video_learning.py`：新增 `CameraMotionBoundsRegressionTest` 回归单测，覆盖边界四舍五入越界、负越界、超界与 `NaN` 特征点过滤。

## [P6-02] 2026-12 — 「星光的追寻」视觉配置与多集视频连续批量学习引擎

### 新增与增强
- `.gitignore`：新增 `videos/` 目录与 `*.mp4`、`*.mkv`、`*.flv`、`*.mov` 忽略规则，防止本地高清跑图录像污染仓库。
- `configs/collectible_profiles.json`：新增 `starlight_pursuit`（「星光的追寻」）3D 大世界高明度星光光团视觉特征配置与 `default_materials` 协同列表。
- `core/vision/video_learner.py` / `core/vision/__init__.py`：新增 `VIDEO_EXTENSIONS`、`discover_videos_in_dir`、`MultiVideoLearningReport` 与 `OpenWorldVideoLearner.learn_from_videos()`，支持多集跑图视频顺序追加学习、持续累积 `TerrainType.ROAD` 可通行走廊与跨视频 `merge_radius` 空间去重合并；同时强化 `F` 提示消失拾取确认兜底归类逻辑。
- `tools/learn_from_video.py`、`start_nav.py`：新增 `--videos` 多文件与 `--video-dir` 目录自动扫描支持（空目录安全退出码 `0`），兼容原有单视频参数。
- `tests/test_p6_02_multi_video_learning.py`：3 项单测（AST 零依赖门禁、`.gitignore` 与 `starlight_pursuit` 特征识别、两集连续学习跨视频去重 + `ROAD` 走廊累积 + `--video-dir` 与空目录安全退出）。

## [P6-01] 2026-12 — 彻底删除历史固定路线与纯 3D 大世界视频视觉学习引擎

### 删除与迁移
- 删除全部 8 份历史固定路线文件：`routes/P1.json` ~ `routes/P8.json`。
- 将底图与流转之柱基础资产（`_map-frame.png`、`_manifest.json`、`_stations.json`）迁移至独立目录 `maps/wishfield/`，`core/app.py` 与 `start_nav.py` 默认彻底脱离 `routes/`。

### 新增与增强
- `configs/collectible_profiles.json` + `core/vision/collectible_detector.py`：新增可配置的 3D 大世界采集物 HSV/几何特征配置加载（`load_profiles_from_json` / `CollectibleDetector.from_profiles_json`）与帧间拾取事件追踪器 `PickupEventTracker`（`PickupEventSignal`）。
- `core/vision/video_learner.py` / `core/vision/__init__.py`：实现零大地图标记依赖的 `OpenWorldVideoLearner`（`VideoLearningConfig` / `VideoLearningReport`），通过左上角小地图定位学习 `TerrainType.ROAD` 可通行走廊，并通过 3D 主画面视觉识别与 `F` 提示消失锚定高置信度资源点、空间聚类入库及导出 `learned_world.json`。
- `tools/learn_from_video.py`、`core/app.py`、`start_nav.py`：新增独立视频学习命令行工具与 `start_nav.py --learn-video` 集成模式。
- `tests/test_p6_01_video_open_world_learning.py`：3 项单测（AST 零依赖门禁、旧路线删除与 `maps/wishfield/` 完整性、合成 `.mp4` 跑图录像大世界学习与 CLI 闭环）；同步平滑迁移受旧路线删除影响的 5 份单测夹具，全量 355 项单测 100% 通过。

## [P5-04] 2026-12 — P5 端到端全链路仿真基准、十项核心指标总决算与最终收官

### 新增
- `tools/eval_p5_end_to_end.py`：零 `ok` / `PySide6` / `pynput` 依赖、全 Mock 零物理输入的 P5 端到端全链路动态采集仿真基准脚本（基于真实 `routes/` 去序种子 `wishfield` 1 区域 / 5 传送点 / 28 资源点，覆盖多材料配额闭环、空点 `UNAVAILABLE_DEPLETED` 重选、沿途新资源 `NEW_RESOURCE_DISCOVERED` 抢占、`OFF_ROUTE` 偏航重算、指令信箱急停熔断与全冷却耗尽安全退出）。
- `tests/test_p5_end_to_end.py`：2 项收官验收单测（全仓库新架构 AST 零禁用依赖终检、端到端基准指标门禁与工作区零 `.db` 残留校验）。
- 同步总决算 `TEST_REPORT.md`（补齐第 5 项采集成功率与第 9 项任务总耗时，形成完整的十项核心验收指标总表，新增第 6 节 P5 专项实测明细与第 7 节实机在线联调检查清单）、`PROJECT_STATUS.md`、`TODO.md`，完成 P0–P5 全部离线重构与闭环验收。

## [P5-03] 2026-12 — 独立运行时装配器、CLI 主入口与控制台遥测/急停桥接

### 新增
- `core/app.py` / `core/__init__.py`：实现 `AppRuntimeConfig`、`snapshot_to_dict` 与 `AutonomousCollectorApp`，一键装配 P1–P5 全链路模块；支持 `dry_run` 离线仿真闭环模式与实机窗口绑定模式、空库自动调用 `extract_legacy_seed` 注入去序资源种子、原子更新 JSON 遥测快照及控制台指令信箱消费。
- `start_nav.py`：零 `ok-script` / 零 `PySide6` / 零 `pynput` 独立命令行启动入口（支持 `--goal`、`--db`、`--seed-routes`、`--max-ticks`、`--max-duration`、`--dry-run`；非干跑且无游戏窗口时安全退出且零盲发键鼠）。
- `console/data.py`、`console/control.py`：增量新增 `autonomous_nav_status`、`build_dashboard_payload`（并在 `snapshot()` 附加 `autonomous_nav` 字段）及 `nav_start` / `nav_stop` / `nav_emergency_stop` 跨进程指令信箱接口，100% 兼容既有控制台 API 与全部既有单测。
- `tests/test_p5_03_app_and_console.py`：4 项单测（AST 零依赖门禁、`dry_run` 全装配与真实 `routes/` 种子加载、控制台遥测解析与 `nav_emergency_stop` 物理级急停联动、`start_nav.py --dry-run` CLI 冒烟）。

## [P5-02] 2026-12 — 17 状态动态采集状态机与端到端任务调度引擎

### 新增
- `core/task/state_machine.py`：实现精确 17 态 `TaskState` 枚举、`ALLOWED_TRANSITIONS`、`TERMINAL_STATES`、`StateTransitionRecord`、`InvalidStateTransitionError` 与 `CollectionStateMachine`（显式合法转移校验、驻留时长追踪、状态超时检测与进入 `COMPLETED`/`ABORTED_SAFE` 终态强制触发全键释放回调）。
- `core/task/engine.py` / `core/task/__init__.py`：实现 `TaskEngineConfig`、`TaskTelemetrySnapshot` 与 `CollectionTaskEngine`，闭环串联 `VisionPipeline`/`pose_provider`、`CollectibleDetector`、`ResourceManager`、`NavDatabase`、`DynamicPlanner`、`RealtimeNavigationController`、`CollectionInteractor` 与 `SafeInputExecutor`；支持最高优先级 `SafetyGuard.poll_once()` 急停熔断、失焦超时安全退出、沿途视觉动态发现新资源点入库与抢占重规划、多材料配额驱动满额收官及无可达目标安全退出。
- `tests/test_p5_02_state_machine_and_engine.py`：5 项全 Mock 集成单测（AST 零依赖门禁、17 态完备性与非法跳转拦截、多材料 2D 运动学+WAL 数据库全链路闭环含空点重规划与沿途发现抢占、NAVIGATING 期间 F12 急停零粘滞熔断、失焦超时与 `NO_REACHABLE_TARGETS` 安全退出）。

## [P5-01] 2026-12 — 采集物视觉检测器与采集交互确认闭环

### 新增
- `core/vision/collectible_detector.py` / `core/vision/__init__.py`：实现纯 OpenCV + NumPy 的 960×540 采集物与 F 键拾取提示检测器 `CollectibleDetector`（多材料 HSV 特征 Profile 注册、高对比胶囊拾取提示 ROI 检测、黑屏/过曝异常画面安全拦截）。
- `core/task/collector.py` / `core/task/__init__.py`：实现 `CollectionOutcomeStatus`、`CollectorConfig`、`CollectionStepResult` 与 `CollectionInteractor`（安全前置门控、多帧存在性判定、静止冷却单次 F 键交互、消失/反馈确认回写 `ResourceManager.mark_collected` 与 `NavDatabase.collection_logs`、空点与超时自动 `mark_unavailable`）。
- `tests/test_p5_01_collector_and_detection.py`：5 项单测（AST 零依赖门禁、合成帧与 `tests/images/` 真实截图夹具验证、采集成功与空点双路径闭环、重试超时与急停/失焦安全阻断）。

## [P4-04] 2026-12 — P4 离线闭环导航仿真基准与端到端验收

### 新增
- `tools/eval_p4_movement.py`：零 `ok`、零物理输入的 P4 离线闭环导航仿真基准脚本（全 Mock `SendInput` 虚拟动力学模型，覆盖多弯道带扰动跟随、四级卡死脱困绕行与强制偏航重规划、失锁单次开图限流与 F12 急停防粘滞门禁）。
- `tests/test_p4_realtime_navigation.py`：P4 端到端验收单测（AST 零依赖门禁、路径到达率 `>= 95%`、异常恢复率 `100%`、安全释放率 `100%`、开图频控 `<= 1` 与零 `.db` 残留断言）。
- 同步回填 `TEST_REPORT.md`（更新第 4、8、10 项核心指标并新增第 5 节 P4 专项明细）、`PROJECT_STATUS.md`、`TODO.md`，完成 P4 全部子任务（`P4-01` ~ `P4-04`），等待验收进入 P5。

## [P4-03] 2026-12 — 四级卡死脱困控制器与实时导航总协调器

### 新增
- `core/movement/recovery.py`：实现 `UnstuckTier`、`RecoveryConfig`、`RecoveryStepOutput`、`StuckDetector`（仅在移动且定位可信时累计位移停滞窗口）与 `UnstuckRecoveryController`（`TIER1_JUMP` → `TIER2_STRAFE` → `TIER3_BACKOFF` → `TIER4_BLOCKED_ESCALATE` 四级递进脱困，升级至 Tier-4 自动在角色朝向前方安全距离处生成硬阻断 `DynamicObstacle`）。
- `core/movement/controller.py`：实现 `NavControllerConfig`、`NavigationTelemetry`、`NavigationTickResult` 与 `RealtimeNavigationController`（闭环串联安全急停/失焦/低置信度停车、严格限流单次大地图校核、`DynamicPlanner`、传送点调度、`PathFollower` 偏航实时重算与 `UnstuckRecoveryController` 动态绕路）。
- `core/movement/__init__.py`：导出脱困与总协调器公共接口。
- `tests/test_p4_03_recovery_and_controller.py`：4 项全 Mock 单元测试（AST 零依赖门禁、四级脱困与 Tier-4 障碍绕路联动、偏航实时重规划闭环收敛、失锁急停与单次开图冷却频控）。

## [P4-02] 2026-12 — PID 航向纠偏控制器与实时视觉闭环路径跟随器

### 新增
- `core/movement/pid.py`：实现与全局角度坐标系（`+x` 东、`+y` 南、逆时针为正）严格对齐的 `normalize_angle_deg`、`shortest_angular_error_deg`、`bearing_to_target_deg`、`PIDConfig` 与 `HeadingPIDController`（微分先行、抗积分饱和、死区抑制、输出限幅）。
- `core/movement/follower.py` / `core/movement/__init__.py`：实现 `FollowerConfig`、`FollowStepResult` 与 `PathFollower`（零定时盲走、低置信度安全前置停车、传送点首段门控、航点到达推进、横向偏航 CTE 检测、大偏差原地转向与弯道/终点防冲出降速）。
- `tests/test_p4_02_pid_and_follower.py`：5 项单测（AST 零依赖门禁、PID 跨界/抗饱和/微分先行/死区、2D 运动学含 90° 急转多拐点闭环仿真收敛、偏航检测/传送门控/低置信度安全停车）。

## [P4-01] 2026-12 — Win32 `SendInput` 硬件扫描码键鼠驱动与安全熔断执行器

### 新增
- `core/contracts.py`：向 `ControlCommand` 增量补充可选布尔字段 `sprint` 与 `emergency_stop`（默认 `False`，零破坏兼容）。
- `core/input_ctrl/keyboard.py`：实现兼容 UE5 的 Win32 `SendInput` 硬件扫描码键盘驱动 `Win32KeyboardDriver`、线程安全防粘滞追踪器 `KeyStateTracker`（含幂等保护、`set_movement_keys` 差量切换与 `atexit` 全释放兜底），以及硬绑定 `SafetyGuard`/前台焦点/定位置信度停车的 `SafeInputExecutor`。
- `core/input_ctrl/mouse.py`：实现 Win32 `SendInput` 鼠标驱动 `Win32MouseDriver`（相对位移 `move_relative`、限幅视角转向 `turn_yaw_deg` 与 `960x540` 客户区归一化点击 `click_at_norm`）。
- `core/input_ctrl/__init__.py`：统一导出键鼠驱动与安全执行器公共接口。
- `tests/test_p4_01_input_driver_and_safety.py`：6 项全 Mock 单测（AST 零依赖与禁 `PostMessage`/`SendMessage` 门禁、扫描码与差量移动、视角限幅与归一化点击、F12 急停/失焦/低置信度停车 3 种安全熔断与防粘滞释放）。

## [P3-04] 2026-12 — P3 离线规划仿真基准与双层动态规划端到端验收

### 新增
- `tools/eval_p3_planner.py`：零 `ok` 依赖的 P3 离线仿真基准脚本（基于 `wishfield` 真实区域、5 传送点与 28 无序资源种子，评测多材料连续调度、7 类动态重规划全覆盖压测、滞回防震荡与不可达降级）。
- `tests/test_p3_dynamic_planner.py`：P3 端到端验收单测（AST 零依赖门禁、规划耗时 `< 25 ms`、7 类重规划 `100.0%`、零震荡与不可达顺位降级断言、零临时 `.db` 残留断言）。
- 同步回填 `TEST_REPORT.md`（更新第 3、6、7 项核心指标并新增第 4 节 P3 专项明细）、`PROJECT_STATUS.md`、`TODO.md`，完成 P3 全部子任务（`P3-01` ~ `P3-04`），等待验收进入 P4。

## [P3-03] 2026-12 — 7 类事件驱动动态重规划引擎与统一规划门面

### 新增
- `core/planner/replanner.py`：实现 `ReplanTrigger`（7 类事件：`TARGET_COLLECTED`、`TARGET_UNAVAILABLE`、`NEW_RESOURCE_DISCOVERED`、`PATH_BLOCKED`、`OFF_ROUTE`、`REGION_CHANGED`、`GOAL_CHANGED`）、`ReplanConfig`、`ReplanContext`、`ReplanDecision`、`min_distance_to_path` 与 `DynamicReplanner`（分级触发 `FULL_RESELECT`/`PATH_ONLY`/`NONE`、联动 `ResourceManager`/`TerrainMap`、`NavDatabase.replan_events` 审计日志落库）。
- `core/planner/pipeline.py`：实现统一双层动态规划门面 `DynamicPlanner` 与 `DynamicPlanResult`（串联配额校验 → 重规划触发判定 → L1 选点 → L2 寻路与不可达自动顺位降级）。
- `core/planner/__init__.py`：导出 `DynamicReplanner`、`DynamicPlanner` 及全部重规划与规划结果数据结构。
- `tests/test_p3_03_replanner_and_pipeline.py`：4 项单测（AST 零禁用依赖、7 类重规划事件全覆盖、L1-L2 不可达自动顺位降级、临时目录 SQLite `replan_events` 审计持久化）。

## [P3-02] 2026-12 — 双层动态规划 Tier-2 地形加权 A* 寻路与视线平滑

### 新增
- `core/planner/pathfinder.py`：实现 `PathfinderConfig`、`PathPlanResult` 与 `TerrainPathfinder`（8 邻域地形加权 A*、防斜向穿角、最大扩展节点预算保护、代价感知 LOS 视线平滑、步行直达 `WALK` 与传送+末段步行 `TELEPORT_THEN_WALK` 双模式自动择优与回退）。
- `core/planner/__init__.py`：导出 `PathfinderConfig`、`PathPlanResult`、`TerrainPathfinder`。
- `tests/test_p3_02_pathfinder.py`：6 项单测（AST 零禁用依赖、悬崖避障与防穿角、道路优先避浅水、动态障碍绕行与不可达/预算保护、传送点混合路由与隔离/未解锁回退、对角线 LOS 视线平滑压缩）。

## [P3-01] 2026-12 — 双层动态规划 Tier-1 目标选择器

### 新增
- `core/contracts.py`：向 `TargetCandidate` 增量补充只读别名属性 `utility_score`、`estimated_cost_sec`、`suggested_teleport_id`、`selection_reason`（向后兼容零破坏）。
- `core/planner/target_selector.py` / `core/planner/__init__.py`：实现 `CollectionGoal`、`TargetSelectionPolicy`、`SelectionContext` 与 `TargetSelector`（多材料配额与满额过滤、有效产出截断、直达 vs 最近已解锁传送点快速可达估算、滞回防抖加成与受阻临时降权，与 Tier-2 网格寻路严格解耦）。
- `tests/test_p3_01_target_selector.py`：5 项单测（AST 零禁用依赖与 Tier-1/2 解耦门禁、多材料配额与满额过滤、收益-成本权衡与传送加速、滞回防抖/受阻降权/失效重选）。

## [P2-04] 2026-12 — 历史路线去序迁移工具与 P2 阶段端到端整合验收

### 新增
- `tools/migrate_legacy_routes.py`：零 `ok` 依赖的历史路线去序迁移适配器与 CLI（`extract_legacy_seed`、`seed_database_and_json`），从 `routes/_manifest.json`、`_stations.json`、`P1–P8.json` 提取 1 区域、5 传送点与 29→28 空间去重无序独立资源节点，彻底剥离所有固定路径顺序字段。
- `tests/test_p2_mapping_and_resource.py`：P2 端到端整合验收测试（AST 零依赖门禁、真实 `routes/` 去序迁移与跨重启恢复、地图/地形/动态障碍/传送点/资源库全链路动态联动）。
- 同步回填 `TEST_REPORT.md`、`PROJECT_STATUS.md`、`TODO.md`，完成 P2 全部子任务（`P2-01` ~ `P2-04`），等待验收进入 P3。

## [P2-03] 2026-12 — SQLite WAL 持久化引擎与动态资源全生命周期管理器

### 新增
- `core/contracts.py`：向 `ResourceStatus` 增量补齐 `COLLECTED_COOLDOWN`、`UNAVAILABLE`、`INVALID` 与大小写归一化方法 `normalize`；向 `ResourceNode` 增量补齐 `z`、`respawn_seconds`、`last_collected_at`、`next_available_at`、`updated_at` 及 `region_id`/`expected_yield` 只读属性（完全向后兼容）。
- `core/storage/db.py` / `core/storage/__init__.py`：实现线程安全、WAL 模式的 `NavDatabase`（`schema_meta` 版本管理、`resource_nodes`、`collection_logs`、`obstacle_hotspots`、`replan_events` 幂等建表、原子事务与批量 upsert/查询/冷却刷新）。
- `core/resource/manager.py` / `core/resource/__init__.py`：实现 `ResourceManager`（多条件与欧氏半径空间检索、到期冷却自动恢复、`mark_collected`/`mark_unavailable`/`mark_invalid` 闭环、`report_discovered_node` 空间去重与置信度融合、JSON 导出/导入双向同步）。
- `tests/test_p2_03_storage_and_resource.py`：5 项临时目录隔离单测（全局 AST 零依赖、SQLite WAL 跨重启持久化、空间检索与冷却自动恢复、失效屏蔽与动态发现去重、JSON 无损往返）。

## [P2-02] 2026-12 — 地形通行代价网格、运行时动态障碍与传送点拓扑路网

### 新增
- `core/mapping/terrain.py`：实现 `TerrainType`（7 类地形及默认代价映射）、`DynamicObstacle`（软惩罚/硬阻断/TTL 过期）与 `TerrainMap`（坐标-栅格双向映射、越界与跨区不可通行拦截、不可通行掩膜与 BGR 色彩规则辅助构造、动态障碍生命周期与过期清理、高频通行/代价查询、Bresenham+精确圆交视线检测、JSON 序列化）。
- `core/mapping/waypoints.py`：实现 `WaypointNode`、`WaypointEdge` 与 `WaypointGraph`（节点/边增删改查、区域/类型/解锁态过滤、同区域最近已解锁传送点查询 `find_nearest_teleport`、零固定顺序耦合的 `routes/_stations.json` 只读适配器 `from_legacy_stations`、JSON 文件持久化）。
- `core/mapping/__init__.py`：导出 `TerrainType`、`DEFAULT_TERRAIN_COSTS`、`terrain_default_cost`、`DynamicObstacle`、`TerrainMap`、`WaypointNode`、`WaypointEdge`、`WaypointGraph`。
- `tests/test_p2_02_terrain_and_waypoints.py`：7 项单测（全局 AST 零依赖检查、地形代价排序与越界/跨区拦截、视线检测、掩膜与色彩构造、动态障碍生命周期与 JSON 往返、传送点过滤与持久化、真实 `routes/_stations.json` 5 站台无序适配）。

## [P2-01] 2026-12 — 独立地图子系统双向坐标变换引擎与多区域注册中心

### 新增
- `core/mapping/coords.py`：实现零外部依赖的 `CoordinateTransform`（支持 `linear` 与 2×3 `affine` 双模式、自动逆矩阵求解与奇异矩阵检测、单点/批量双向变换、像素比例尺查询、JSON 序列化）及同区域 `world_distance`（跨区域严格抛出 `ValueError`）。
- `core/mapping/region.py`：实现 `WorldBounds`（包含/边界裁剪/从图像与变换推导）、`RegionDescriptor`（元数据、转 `RegionMap` 契约、序列化）与 `RegionRegistry`（多区域注册/激活切换/按坐标查区域/JSON 读写/兼容 `routes/_manifest.json` 的无固定路点只读适配器 `from_legacy_manifest`）。
- `core/mapping/__init__.py`：统一导出 `core/mapping` 公共接口。
- `tests/test_p2_01_coords_and_region.py`：6 项单测（全局 AST 零依赖检查、线性与旋转仿射 100 点 `< 1e-6 px` 闭环精度、跨区域测距与奇异矩阵拦截、多区域边界与 JSON 往返、真实 `routes/_manifest.json` 零固定路点适配验证）。

## [P1-05] 2026-12 — 统一视觉定位流水线门面、P1 离线基准评测与验收收口

### 新增
- `core/contracts.py` / `core/vision/pipeline.py`：新增不可变契约 `VisionFrameResult` 与统一门面 `VisionPipeline`（串联预处理 → 朝向 → 两阶段定位 → 置信度与恢复状态机；闭环响应 `TRIGGER_FEATURE_RESYNC`；`LOST`/不可信时强制置空 `pose.coord`）。
- `tools/eval_p1_vision.py`：零 `ok` 依赖的 P1 离线多场景基准、离线实机截图评测与可选只读实机冒烟脚本。
- `tests/test_p1_vision_localization.py`：P1 阶段端到端验收单测（AST 零依赖门禁、流水线契约与耗时上限、多场景基准阈值断言）。
- 同步回填 `TEST_REPORT.md`、`PROJECT_STATUS.md`、`TODO.md`，完成 P1 全部子任务（P1-01 ~ P1-05），等待验收进入 P2。

## [P1-04] 2026-12 — 多因子 4 级定位置信度评估与递进恢复状态机

### 新增
- `core/contracts.py`：增量补充 `RecoveryState` 枚举与 `LocalizationDecision` 决策契约。
- `core/vision/confidence.py`：`ConfidenceEvaluator`（匹配分 + 仿射内点率 + 朝向置信度 + UI 遮挡比 + 预测残差 + 滞回防抖）与 `LocalizationRecoveryFSM`（5 态递进恢复、`LOW/LOST` 强制停车与不可信标记、大地图校核冷却与滑窗限流，零键鼠直接调用）。
- `core/vision/__init__.py`：导出置信度与恢复状态机全部接口与动作常量。
- `tests/test_p1_04_confidence_and_recovery.py`：6 项单测（AST 纯度与无输入调用检查、4 级分级与滞回、5 态递进与冷却限流、连续 HIGH 平滑恢复、P1 全链路正常→遮挡→恢复端到端串联）。

## [P1-03] 2026-12 — 独立仿射运动门控与两阶段小地图连续帧定位器

### 新增
- `core/vision/camera_motion.py`：`MinimapMotionEstimator`（稀疏光流前向-后向一致性校验 + RANSAC 2×3 仿射求解 + 中心位移分解与一致性门控，零 `ok` 依赖）。
- `core/vision/minimap_locator.py`：`MapCoordinateTransform`、`LocatorConfig`、`MinimapLocator`（局部 ROI 掩膜模板匹配 + 3×3 亚像素细化 + 失锁 ORB/AKAZE 全局重同步 + 物理步长/仿射门控 + 自适应 2D α-β 状态滤波）。
- `core/contracts.py` / `core/vision/__init__.py`：向 `PoseEstimate` 增量补充 `raw_match_score`、`affine_inlier_ratio`、`tracking_mode`、`velocity_px_s`、`locate_ms` 字段并导出新算子。
- `tests/test_p1_03_minimap_locator.py`：5 项单测（全局 AST 纯度、仿射平移校验、50 帧连续轨迹基准、3 帧遮挡与远距离跳变门控、`world.png` 端到端串联与耗时验证）。

## [P1-02] 2026-12 — 小地图圆形去边预处理与角色朝向/角速度估计

### 新增
- `core/contracts.py`：增量补充 `MinimapPatch` 与 `HeadingEstimate` 数据契约，明确 `PoseEstimate` 平面导航角约定（正东 `0°`、正北 `+90°`、逆时针为正、`[-180°, 180°)`）。
- `core/vision/minimap_preprocess.py`：`MinimapConfig` 与 `MinimapPreprocessor`（基于 960×540 校准圆心 `(90, 60)` / 半径 `53`，双环去 UI 边框与中心图标掩膜、高饱和 UI 标记抑制、黑屏/过曝遮挡检测）。
- `core/vision/heading.py`：`HeadingConfig`、`HeadingEstimator` 及跨边界角差工具（PCA 主轴 + 尖端/凹陷/光锥 180° 消歧 + 连续帧角速度估计）。
- `tests/test_p1_02_minimap_and_heading.py`：8 项单测（AST 纯度、掩膜与遮挡、24 角度合成基准、跨边界角速度与 `world.png`/`map.png` 实机截图冒烟测试）。

## [P1-01] 2026-12 — 独立 `core/` 基础设施、安全急停总线与零泄漏 Win32 抓帧后端

### 新增
- `core/contracts.py`：定义全局零 Win32/OK 依赖数据契约（`ConfidenceLevel`、`ResourceStatus`、`TaskState`、`FramePacket`、`WorldCoord`、`PoseEstimate`、`RegionMap`、`ResourceNode`、`TargetCandidate`、`PlannedPath`、`ControlCommand`）。
- `core/safety.py`：独立全局安全守卫 `SafetyGuard`（后台守护线程 `GetAsyncKeyState` 监听 `VK_F12/VK_END`、外部 `trigger_estop`、受控 `reset`、窗口失焦阻断 `is_action_allowed`）。
- `core/input_ctrl/window.py`：纯 Win32 `GameWindowLocator`（进程/窗口类/标题校验、客户区屏幕坐标换算、DPI 感知与前台焦点检测，严禁 `MoveWindow`）。
- `core/input_ctrl/capture.py`：`CaptureBackend` 抽象与零 GDI 泄漏 `Win32BitBltCapture`（严格 `try...finally` 句柄配对释放、全黑/最小化帧拦截、`960x540` 归一化输出）。
- `tests/test_p1_01_capture_and_safety.py`：11 项离线单元测试（AST 纯度守卫、物理急停、1000 帧 GDI 配对零泄漏、全黑帧拦截）。

## [P0] 2026-12 — 项目重构审计、技术选型与治理体系初始化

### 新增
- **P0-01 全量只读审计**：新增 `docs/p0/ARCHITECTURE_AUDIT.md` 与 `docs/p0/DEPENDENCY_REPORT.md`，完成 155 个追踪文件与 89 个 Python 模块的 AST 扫描，精确查明 OK-script 33 个直接导入文件与 3 条耦合链，确认零付费 API 调用。
- **P0-02 开源调研与选型**：新增 `docs/p0/TECH_STACK.md`，完成 `Whimbox` (GPL-3.0)、`Osprey` (MIT)、`BetterGI` (GPL-3.0)、`BGI-quest-scripts` (无 LICENSE) 源码级与协议核查，确定七大模块独立技术栈。
- **P0-03 架构定稿与治理文档**：
  - 新增 `docs/p0/REFACTOR_PLAN.md`（独立 `core/` 目录拓扑、七大模块接口契约、OK-script 三条耦合链剥离策略、P1–P5 里程碑矩阵与 P1-01~P1-05 详细拆解）。
  - 初始化根目录 7 份长期治理文档：`PROJECT_CONTEXT.md`、`ARCHITECTURE.md`、`PROJECT_STATUS.md`、`DECISIONS.md`、`TODO.md`、`TEST_REPORT.md`、`CHANGELOG.md`。

### 清理
- 删除此前未跟踪的过期草稿 `docs/ARCHITECTURE_AUDIT.md`、`docs/DEPENDENCY_REPORT.md`、`docs/REFACTOR_PLAN.md`，统一以 `docs/p0/` 作为 P0 唯一权威档案目录。

### 影响范围
- 零已追踪源码、测试、配置或路由文件被修改（基线 `main@e62ef98` 保持完整）。
