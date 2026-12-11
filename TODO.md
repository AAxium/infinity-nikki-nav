# 任务队列与验收清单（TODO）

## P0 阶段收尾待办
- [x] `P0-01`：仓库全量只读审计与 OK-script 耦合盘点（`docs/p0/ARCHITECTURE_AUDIT.md`、`docs/p0/DEPENDENCY_REPORT.md`）
- [x] `P0-02`：4 个参考项目源码/许可证调研与技术栈选型（`docs/p0/TECH_STACK.md`）
- [x] `P0-03`：新架构定稿、平滑迁移方案、清理过期草稿与根目录 7 份治理文档初始化（`docs/p0/REFACTOR_PLAN.md`）
- [x] **用户审批 P0 交付物并签发 P1 启动指令**

---

## P1 阶段任务队列：独立视觉定位与无 OK-script 捕获层

- [x] **P1-01：`Input_Ctrl` 独立窗口捕获层与 `BitBlt` 后端**
  - 交付：`core/contracts.py`、`core/safety.py`、`core/input_ctrl/{window.py,capture.py}`、`tests/test_p1_01_capture_and_safety.py`
  - 验收：AST 验证零 `ok`/`pynput`/`PySide6` 导入；1000 帧 GDI 句柄配对零泄漏；全黑帧与最小化拦截通过；11 项新单测 + 247 项既有单测全部通过。
- [x] **P1-02：圆形小地图裁剪、去边预处理与朝向估计**
  - 交付：`core/vision/{__init__.py,minimap_preprocess.py,heading.py}`、`tests/test_p1_02_minimap_and_heading.py`
  - 验收：AST 零禁用依赖；24 角度合成基准平均误差 `0.612°`（< 3.0°）、最大误差 `2.237°`（< 6.0°）、零 180° 反转；`world.png` 单帧预处理+朝向耗时 `0.732 ms`（< 5 ms）；全量 266 项单测通过。
- [x] **P1-03：两阶段小地图连续帧定位器（融合 `camera_motion.py` 仿射校验）**
  - 交付：`core/vision/{camera_motion.py,minimap_locator.py}`、`tests/test_p1_03_minimap_locator.py`
  - 验收：50 帧合成连续轨迹平均误差 `0.454 px`（< 3.0 px）、最大误差 `1.961 px`（< 8.0 px）、Tracking 占比 `98.0%`（49/50）、单帧 Tracking 耗时 `2.244 ms`（< 15 ms）；3 帧遮挡与远距离跳变 100% 门控拦截并自动恢复；全量 271 项单测通过。
- [x] **P1-04：4 级定位置信度与定位丢失恢复状态机**
  - 交付：`core/vision/confidence.py`、`tests/test_p1_04_confidence_and_recovery.py`
  - 验收：多因子 4 级置信度 + 滞回防抖；`LOW/LOST` 恒触发停车且 `LOST` 恒置不可信；5 态递进恢复（`NORMAL_TRACKING -> SHORT_RESAMPLE -> FEATURE_RESYNC -> MAP_CHECK_REQUESTED -> CRITICAL_LOST`）与大地图冷却限流通过；P1 全链路端到端串联与全量 277 项单测通过。
- [x] **P1-05：P1 离线基准与实机走动回放验收**
  - 交付：`core/vision/pipeline.py`、`tools/eval_p1_vision.py`、`tests/test_p1_vision_localization.py`、`TEST_REPORT.md`
  - 验收：`VisionPipeline` 端到端闭环通过；多场景离线基准定位成功率 `100.0%`、平均位置误差 `0.367 px`、平均朝向误差 `0.065°`、安全停车率 `100.0%`、平均耗时 `5.771 ms`；全量 281 项单测通过；实机在线项如实标注未验证。
- [x] **用户审批 P1 交付物并签发 P2 启动指令**（已通过 `P1-VERIFY` 验收）

---

## P2 阶段任务队列：地图坐标系与资源数据库

- [x] **P2-01：多模式双向坐标变换引擎与多区域地图注册中心**
  - 交付：`core/mapping/{__init__.py,coords.py,region.py}`、`tests/test_p2_01_coords_and_region.py`
  - 验收：AST 验证零禁用依赖；线性/旋转仿射 100 点双向闭环最大误差 `1.214e-13 px` / `2.344e-13 px`（远低于 `1e-6 px`）；多区域边界裁剪、跨区域测距异常、JSON 持久化与 `routes/_manifest.json` 零固定路点适配均通过；6 项新单测 + 281 项既有单测（全量 287 项）全部通过。
- [x] **P2-02：地形通行代价网格、运行时动态障碍与传送点拓扑路网**
  - 交付：`core/mapping/{terrain.py,waypoints.py}`、`tests/test_p2_02_terrain_and_waypoints.py`
  - 验收：AST 验证零禁用依赖；7 类地形代价排序与越界/跨区安全拦截、软惩罚叠加与硬阻断、TTL 过期清理与 JSON 序列化往返、视线检测、`find_nearest_teleport` 解锁/区域过滤及 `routes/_stations.json` 5 站台无序适配全部通过；7 项新单测 + 287 项既有单测（全量 294 项）全部通过。
- [x] **P2-03：SQLite WAL 持久化引擎与动态资源全生命周期管理器**
  - 交付：`core/storage/{__init__.py,db.py}`、`core/resource/{__init__.py,manager.py}`、`tests/test_p2_03_storage_and_resource.py`
  - 验收：AST 验证零禁用依赖；SQLite WAL 模式与 4 张核心表跨重启持久化、多条件与空间半径检索、采集冷却自动恢复、`mark_unavailable` 即时屏蔽、视觉动态发现 `merge_radius` 空间去重融合及 JSON 双向同步全部通过；5 项新单测 + 294 项既有单测（全量 299 项）全部通过，零测试 `.db` 残留。
- [x] **P2-04：历史路线去序迁移工具与 P2 端到端整合验收**
  - 交付：`tools/migrate_legacy_routes.py`、`tests/test_p2_mapping_and_resource.py`、`TEST_REPORT.md`
  - 验收：AST 验证 `core/` 与迁移工具零禁用依赖；真实 `routes/` 提取 1 区域 / 5 传送点 / 29→28 去重无序资源点（零固定路线序号字段）；地图+障碍+传送点+资源库全链路联动与跨重启恢复通过；P2 共 21 项单测 + 全量 302 项回归全部通过。
- [x] **用户审批 P2 交付物并签发 P3 启动指令**（已通过 `P2-VERIFY` 验收）

---

## P3 阶段任务队列：双层动态路线规划

- [x] **P3-01：Tier-1 动态目标选择器（`core/planner/target_selector.py`）**
  - 交付：`core/planner/{__init__.py,target_selector.py}`、`tests/test_p3_01_target_selector.py`
  - 验收：AST 验证零禁用依赖且与 Tier-2 寻路器严格解耦；多材料配额紧迫度与满额过滤、传送点加速可达估算、滞回防抖与受阻降权、失效/采集后立即重选全部通过；5 项新单测 + 302 项既有单测（全量 307 项）全部通过。
- [x] **P3-02：Tier-2 地形加权 A* 寻路与视线平滑（`core/planner/pathfinder.py`）**
  - 交付：`core/planner/pathfinder.py`、`tests/test_p3_02_pathfinder.py`
  - 验收：AST 验证零禁用依赖；8 邻域加权 A*、防穿角、道路优先避浅水、动态障碍绕行与不可达/预算保护、传送点混合路由与回退、LOS 视线平滑全部通过；6 项新单测 + 307 项既有单测（全量 313 项）全部通过；60×60 障碍图单次寻路均值 `16.214 ms`。
- [x] **P3-03：事件驱动动态重规划引擎与统一规划门面（`core/planner/{replanner.py,pipeline.py}`）**
  - 交付：`core/planner/{replanner.py,pipeline.py}`、`tests/test_p3_03_replanner_and_pipeline.py`
  - 验收：AST 验证零禁用依赖；全部 7 类重规划事件（`TARGET_COLLECTED` / `TARGET_UNAVAILABLE` / `NEW_RESOURCE_DISCOVERED` / `PATH_BLOCKED` / `OFF_ROUTE` / `REGION_CHANGED` / `GOAL_CHANGED`）准确响应、L1-L2 不可达自动顺位降级、临时库 `replan_events` 审计持久化全部通过；4 项新单测 + 313 项既有单测（全量 317 项）全部通过。
- [x] **P3-04：P3 离线规划仿真基准与端到端验收**
  - 交付：`tools/eval_p3_planner.py`、`tests/test_p3_dynamic_planner.py`、`TEST_REPORT.md`
  - 验收：AST 验证 `core/` 与 `eval_p3_planner.py` 零禁用依赖；多材料基准 L1+L2 规划均值 `1.339 ms`（< 25 ms）、资源效率 `0.2434` 产出/秒、传送省时 `78.0%`、7 类重规划响应准确率 `100.0%`、滞回 0 震荡、不可达顺位降级通过；P3 共 17 项单测 + 全量 319 项回归全部通过。
- [x] **用户审批 P3 交付物并签发 P4 启动指令**（已通过 `P3-VERIFY` 验收）

---

## P4 阶段任务队列：闭环导航控制与底层输入

- [x] **P4-01：Win32 `SendInput` 硬件扫描码键鼠驱动与安全熔断执行器**
  - 交付：`core/input_ctrl/{keyboard.py,mouse.py,__init__.py}`、`tests/test_p4_01_input_driver_and_safety.py`
  - 验收：AST 验证零禁用依赖且严禁 `PostMessage`/`SendMessage`；扫描码构造与差量移动不断触、视角灵敏度限幅与客户区归一化点击、急停/失焦/低置信度停车 3 种工况自动 `release_all()` 防粘滞并拦截后续输入均通过；6 项新单测 + 319 项既有单测（全量 325 项）全部通过。
- [x] **P4-02：PID 航向控制器与实时视觉闭环路径跟随器**
  - 交付：`core/movement/{__init__.py,pid.py,follower.py}`、`tests/test_p4_02_pid_and_follower.py`
  - 验收：AST 验证零禁用依赖；`-179°/+179°` 跨界最短角差、微分先行防冲击、抗积分饱和与死区抑制通过；2D 运动学含 90° 急转折线闭环收敛至终点（弯道/终点自动降速取消冲刺）、CTE 偏航检测、传送点首段门控与低置信度安全停车全部通过；5 项新单测 + 325 项既有单测（全量 330 项）全部通过。
- [x] **P4-03：四级卡死脱困控制器与实时导航总协调器**
  - 交付：`core/movement/{recovery.py,controller.py}`、`tests/test_p4_03_recovery_and_controller.py`
  - 验收：AST 验证零禁用依赖；四级递进脱困（`TIER1_JUMP` → `TIER2_STRAFE` → `TIER3_BACKOFF` → `TIER4_BLOCKED_ESCALATE`）与前方硬障碍自动注入绕路、偏航实时重规划闭环收敛、失锁全键释放与大地图冷却单次限流全部通过；4 项新单测 + 330 项既有单测（全量 334 项）全部通过。
- [x] **P4-04：P4 离线闭环导航仿真基准与端到端验收**
  - 交付：`tools/eval_p4_movement.py`、`tests/test_p4_realtime_navigation.py`、`TEST_REPORT.md`
  - 验收：AST 验证 `core/` 与 `eval_p4_movement.py` 零禁用依赖；路径到达率 `100.0%`（5/5）、异常恢复率 `100.0%`、低置信度与 F12 急停全键释放率 `100.0%`、冷却窗大地图打开受限 `1` 次、单步均值 `0.0396 ms`；P4 共 17 项单测 + 全量 336 项回归全部通过。
- [x] **用户审批 P4 交付物并签发 P5 启动指令**（已通过 `P4-VERIFY` 验收）

---

## P5 阶段任务队列：动态采集任务引擎与端到端闭环

- [x] **P5-01：采集物视觉检测器与采集交互确认闭环**
  - 交付：`core/vision/collectible_detector.py`、`core/task/{__init__.py,collector.py}`、`tests/test_p5_01_collector_and_detection.py`
  - 验收：AST 验证零禁用依赖；960×540 合成帧与 `tests/images/` 真实截图夹具验证通过（`map.png` 零误报提示）；采集成功回写 `COLLECTED_COOLDOWN` + 流水、空点即时 `UNAVAILABLE_DEPLETED`（0 无效按键）、重试超时保护与急停/失焦阻断全部通过；5 项新单测 + 336 项既有单测（全量 341 项）全部通过。
- [x] **P5-02：17 状态动态采集状态机与端到端任务调度引擎**
  - 交付：`core/task/{state_machine.py,engine.py,__init__.py}`、`tests/test_p5_02_state_machine_and_engine.py`
  - 验收：AST 验证零禁用依赖；精确 17 态枚举与合法转移校验、终态自动全键释放回调；2D 运动学 + WAL 数据库多材料闭环（空点 `UNAVAILABLE_DEPLETED` 重规划 + 沿途新发现 `starlight_crystal` 抢占入库 + 满额 `COMPLETED` + 3 条 confirmed 流水）；F12 急停单步熔断零粘滞、后台失焦超时与 `NO_REACHABLE_TARGETS` 安全退出全部通过；5 项新单测 + 341 项既有单测（全量 346 项）全部通过。
- [x] **P5-03：独立系统运行时装配器、CLI 主入口与控制台遥测/急停桥接**
  - 交付：`core/app.py`、`core/__init__.py`、`start_nav.py`、`console/{data.py,control.py}`、`tests/test_p5_03_app_and_console.py`
  - 验收：AST 验证 `core/` 全包与 `start_nav.py` 零禁用依赖；`AutonomousCollectorApp(dry_run=True)` 自动从真实 `routes/` 去序加载 1 区域 / 5 传送点 / 28 独立资源种子并原子刷新遥测 JSON；`console/data.py`（`build_dashboard_payload` / `autonomous_nav_status`）与 `console/control.py`（`nav_start` / `nav_stop` / `nav_emergency_stop`）零破坏集成，Web 端急停单步触发 `SafetyGuard` 急停与零粘滞释放；`start_nav.py --dry-run` 正常退出码 `0`；4 项新单测 + 346 项既有单测（全量 350 项）全部通过。
- [x] **P5-04：P5 端到端全链路仿真基准、十项核心指标总决算与最终验收**
  - 交付：`tools/eval_p5_end_to_end.py`、`tests/test_p5_end_to_end.py`、`TEST_REPORT.md`
  - 验收：全仓库重构代码（`core/` + `start_nav.py` + P1–P5 独立工具）AST 零禁用依赖终检通过；多材料端到端闭环（`stardust:4 + starlight_crystal:2`）达成 `COMPLETED`，有效采集成功率 `100.0%`（6/6）、模拟总耗时 `13.1 s`（CPU `916.41 ms` / 单步 `6.9955 ms`）、急停全键释放率 `100.0%`、冷却耗尽安全退出 `NO_REACHABLE_TARGETS`；`TEST_REPORT.md` 十项核心指标总表 100% 填充完整；P5 共 16 项单测 + 全量 352 项回归全部通过。

---

## P6 阶段任务队列：纯 3D 大世界视频视觉学习（彻底告别固定路线）

- [x] **P6-01：彻底删除 `routes/P1–P8.json`、迁移 `maps/wishfield/` 并构建纯大世界视频学习引擎**
  - 交付：`maps/wishfield/{_map-frame.png,_manifest.json,_stations.json}`、`configs/collectible_profiles.json`、`core/vision/{video_learner.py,collectible_detector.py,__init__.py}`、`tools/learn_from_video.py`、`core/app.py`、`start_nav.py`、`tests/test_p6_01_video_open_world_learning.py`
  - 验收：`routes/P1.json`–`P8.json` 全部删除；AST 验证 `core/` + `start_nav.py` + `tools/learn_from_video.py` 零禁用依赖；合成 `.mp4` 跑图录像闭环验证小地图定位、3D 主画面 `F` 提示消失高置信度拾取锚定、视野多帧发现、`TerrainType.ROAD` 走廊学习、数据库与 `learned_world.json` 持久化及 `start_nav.py --learn-video --learn-only` CLI 全部通过；全量 355 项单测通过。
- [x] **P6-02：「星光的追寻」视觉配置与多集视频连续批量学习/跨视频去重**
  - 交付：`.gitignore`、`configs/collectible_profiles.json`、`core/vision/{video_learner.py,__init__.py,camera_motion.py}`、`tools/learn_from_video.py`、`start_nav.py`、`tests/test_p6_02_multi_video_learning.py`
  - 验收：`.gitignore` 忽略 `videos/` 与视频后缀；`starlight_pursuit` 视觉特征加载与 `F` 提示消失兜底归类通过；两集连续视频学习保留双段 `ROAD` 走廊、交界重叠点自动去重合并并累计观测计数；`P6-02-FIX` 修复光流掩膜边界越界 Bug；4 项新单测 + 355 项既有单测（全量 359 项）全部通过。
- [x] **P6-03：任意分辨率自适应、小地图圆环自动定心/多尺度匹配与无 `F` 提示触碰吸收采集**
  - 交付：`core/vision/frame_normalizer.py`、`core/vision/{minimap_preprocess.py,minimap_locator.py,collectible_detector.py,video_learner.py,__init__.py}`、`core/input_ctrl/mouse.py`、`configs/collectible_profiles.json`、`tests/test_p6_03_arbitrary_resolution_and_contact_pickup.py`
  - 验收：AST 零禁用依赖；960×540 直通零退化，16:10/21:9/4:3 与信箱黑边自动裁剪；小地图 `+22px` Y 偏移圆环自动定心与 `0.70x` 多尺度重同步通过；校准「星光的追寻」真实四芒星暖金白 HSV 并实现 `ContactPickupTracker` 无 `F` 提示触碰吸收（真机两集录像实跑触发 324 次触碰吸收）；全量 363 项单测通过。
- [x] **P6-04：多区域地图归档、大地图截图自动拼接导入与跨区域视频学习**
  - 交付：`maps/star_sea/{_map-frame.png,_manifest.json,_stations.json}`、`tools/build_region_map.py`、`core/vision/video_learner.py`、`tools/learn_from_video.py`、`start_nav.py`、`tests/test_p6_04_multiregion_map_builder.py`
  - 验收：AST 零禁用依赖；`maps/star_sea/` 归档就位并保留 `maps/wishfield/` 软兼容；`tools/build_region_map.py` 自动裁除大地图 UI 侧边栏并无缝拼接 3 张重叠截图输出 `_map-frame.png` + `_manifest.json` + `_stations.json`；`OpenWorldVideoLearner` 多区域自动切换（`miraland -> firework_isles`）与分区域落库/走廊记录全部通过；4 项新单测 + 363 项既有单测（全量 367 项）全部通过。
- [x] **P6-05：视频大地图帧离线提取、实机受控大地图自动抓图与下集触碰吸收根因排查**
  - 交付：`.gitignore`（新增 `maps/raw/`）、`tools/extract_map_from_video.py`、`tools/capture_region_map.py`、`tests/test_p6_05_map_acquisition.py`
  - 验收：AST 零禁用依赖；`is_full_map_screen` 通过合成测试与真实 `tests/images/{map,world}.png` 精度校验；轨道 A 扫描两集教程录像（1241 帧，含左下角滑条与左上角「地图」标题双重复核）确认均为 `0` 帧大地图画面；轨道 B 全 Mock 校验无窗口/失焦/非大地图/F12 急停零物理输入与 2×2 网格零粘滞；实测查明下集 `contact_pickups_confirmed=0` 纯因 `localized_frames==0`（无位姿过滤下检出 `572` 帧光球 / `184` 次触碰触发）；3 项新单测 + 367 项既有单测（全量 370 项）全部通过。
- [x] **P6-07：鼠标左键拖拽抓图升级、跨区视频学习提速与主程序多区域加载打通**
  - 交付：`core/input_ctrl/mouse.py`、`tools/capture_region_map.py`、`core/vision/video_learner.py`、`tools/learn_from_video.py`、`core/app.py`、`start_nav.py`、`tests/test_p6_07_drag_capture_and_multiregion_runtime.py`
  - 验收：AST 零禁用依赖；鼠标左键中央安全区平滑插值拖拽（`drag_norm`）、中途急停/失焦零粘滞、实时 MAD 位移校验（`MAD < 1.5` 告警 `pan_effective=False`）；连续 20 帧 `LOST` 跨区全图重同步准确节流至 4 次 + 粗-精两级候选筛选 + 10% 周期 stderr 进度日志；`AutonomousCollectorApp` / `start_nav.py` 自动扫描注册 `maps/` 全部有效区域并自动切换至目标材料节点最多区域（真实 `data/nav.db` 干跑成功锁定采集 `star_sea:starlight_pursuit`）；4 项新单测 + 370 项既有单测（全量 374 项）全部通过。
- [x] **P6-08：多尺度异构底图粗筛修复、精搜模板门禁校准与全 6 区域重跑验收**
  - 交付：`core/vision/video_learner.py`、`core/vision/minimap_locator.py`、`tools/learn_from_video.py`、`tests/test_p6_08_multiscale_coarse_ranking.py`
  - 验收：AST 零禁用依赖；10 帧实测标定确认纯净全景底图最佳倍率为 `0.14x–0.22x`（峰值 `0.69–0.888`）；修复 `_build_coarse_region_maps`（`<=1280px` 保持 1.0x，更大图 0.5x）、`_rank_regions_coarse` 多尺度异构粗筛 Top-2、区域粘性优先与每段视频重同步重置，以及 `MinimapLocator` B3 多尺度择优覆盖与 `14 px` 门禁；全 6 区域重跑综合定位率达 `57.64%`（上集 `56.58%` / 下集 `58.74%`），学出 `222` 个独立 `starlight_pursuit` 节点与 `511` 格 `ROAD` 走廊；2 项新单测 + 374 项既有单测（全量 376 项）全部通过。
- [x] **P6-09：实机运行时多尺度底图参数对齐、触碰采集模式、零输入定位探针与 `--focus-game` 自动切窗**
  - 交付：`configs/collectible_profiles.json`、`core/app.py`、`core/task/{collector.py,engine.py}`、`start_nav.py`、`tests/test_p6_09_live_runtime_alignment.py`
  - 验收：AST 零禁用依赖；`AutonomousCollectorApp` 对全景底图/自适应模式自动开启 `auto_detect_circle=True`、`multiscale_enabled=True`、`min_multiscale_tpl_px=14` 与 `0.14x–1.0x` 多尺度；`starlight_pursuit` 启用 `interaction_mode: contact` 无 `F` 提示零按键自动确认采集成功并回写冷却（普通材料仍保留 `F` 交互）；`start_nav.py --probe-live` 零盲发输出定位自检 JSON，`--focus-game` 自动 Win32 前置激活游戏窗口；5 项新单测 + 376 项既有单测（全量 381 项）全部通过。
- [x] **P6-10：多通道输入后端（`--input-backend`）、输入通道探针、3 项实机稳定性修复与纯只读视觉领航模式（`--assist-mode`）**
  - 交付：`core/input_ctrl/{__init__.py,keyboard.py,window.py,serial_hid.py}`、`tools/probe_input_channels.py`、`configs/collectible_profiles.json`、`core/task/{state_machine.py,collector.py,engine.py}`、`core/app.py`、`start_nav.py`、`tests/test_p6_10_read_only_assist_and_stability.py`、`tests/test_p6_10_input_bypass_and_stability.py`
  - 验收：AST 零禁用依赖；修复 64 位 `SendInput` `argtypes` 并实现 5 种可切换输入后端（`scancode` / `dev_compat` / `hwnd_msg` / `xinput` / `serial_hid`）与 `SafetyGuard` `F12`/`End` 急停全释放；新增 `tools/probe_input_channels.py` 受控 MAD 通道自动探针；收紧 `starlight_pursuit` 阈值与发现冷却、`REPLANNING` 失锁转 `RECOVERING_LOCALIZATION`、`--assist-mode` 零注入实时领航与 1 Hz 心跳；11 项新单测 + 381 项既有单测（全量 392 项）全部通过。
- [x] **P6-12：学习点位叠图可视化、离群假点审计与带自动备份安全清洗工具**
  - 交付：`tools/visualize_learned_world.py`、`tests/test_p6_12_world_audit_and_visualization.py`
  - 验收：AST 零禁用依赖；基于 `core/mapping/coords.py` 将 6 区域资源点与 ROAD 走廊投影叠图导出至 `cache/map_audit/<region>_overlay.png` 与 `overview_6regions.png`；四类异常体检（越界/孤立/重复/低纹理）、`--prune-dry-run` 零写库与 `--apply-prune` SQLite 原子备份清洗均通过单测；对真实 `data/nav.db`（226 节点）完成只读体检零改动；3 项新单测 + 392 项既有单测（全量 395 项）全部通过。
- [x] **P6-13：运动遥测录制、PID 转向防过冲阻尼与分级卡死脱困升级**
  - 交付：`configs/v34_nav_params.json`、`core/movement/{pid.py,recovery.py,controller.py}`、`core/task/engine.py`、`core/app.py`、`start_nav.py`、`tools/analyze_live_trace.py`、`tests/test_p6_13_pid_damping_and_stuck_recovery.py`
  - 验收：AST 零禁用依赖；PID 航向死区 `6.0°`/单步像素限幅 `90 px`/变化率平滑 `12°/步` 与 `55°` 原地先转后走通过单测；3 级卡死脱困（过矮障跳跃观察 1.5s → 后退 0.35s+侧移跳跃 0.6s → 障碍写入+目标冷却+`FULL_TARGET_RESELECT`）与 `F12` 急停零粘滞通过单测；`--trace-movement` JSONL 录制与 `tools/analyze_live_trace.py` 振荡率/有效奔跑占比/单点耗时分析通过；4 项新单测 + 395 项既有单测（全量 399 项）全部通过。

---

## 最终总验收与实机联调
- [ ] **放入「星光的追寻」上下两集录像执行批量学习 & 真实游戏窗口实机在线联调**（运行 `python tools/learn_from_video.py --video-dir videos --materials starlight_pursuit` 后运行 `python start_nav.py --goal starlight_pursuit=5`）
