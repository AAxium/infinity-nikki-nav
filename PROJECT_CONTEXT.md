# 项目上下文与核心原则（PROJECT_CONTEXT）

> 本文档为《无限暖暖动态地图导航与资源采集系统》的唯一背景与约束真相源，供每次新会话快速恢复完整上下文。

## 1. 项目愿景
将原基于 OK-script 的《无限暖暖》自动化方案，分阶段平滑重构为一个**完全独立于 OK-script** 的视觉导航与动态资源采集系统：
- 能够持续通过小地图识别角色位置与朝向（无需频繁开大地图）；
- 能够建立并维护独立于路线的多区域地图与资源点数据库；
- 能够按材料目标与数量动态选择下一个采集点、规划实际避障路径并实时重规划。

## 2. 不可违背的核心铁律
1. **彻底去 OK-script 化**：不再以 `ok-script` 作为核心框架；新核心包 `core/` 严禁导入 `ok`。
2. **动态路线优先**：明确拒绝“固定录制路线作为核心”；地图数据与路线结果彻底解耦。
3. **双层规划解耦**：严格分离「第一层：资源目标选择（收益-成本评分）」与「第二层：加权 A*/Dijkstra 实际寻路」。
4. **闭环反馈控制**：明确拒绝“纯固定按键时间导航”；移动必须受实时位姿与朝向反馈驱动。
5. **低置信度必停车**：定位置信度降至 `LOW/LOST` 时立即停车并尝试恢复，严禁伪造坐标或盲目移动。
6. **合规与轻量化**：零内存读写、零游戏文件修改、零付费 API、零未经批准的大型模型或重型框架；实机验证须区分环境与真实证据。
7. **持续推送 GitHub**：此后每次完成代码更新并通过测试验收后，均须自动提交并推送至新仓库远程 `nav`（`https://github.com/AAxium/infinity-nikki-nav.git`，`main` 分支），提交时排除 `cache/`、`logs/` 等运行期产物。

## 3. 现有可复用资产（P0-01 审计确认）
- **视觉与运动补偿**：`tasks/dust_vision.py`（抗换装脚底定位、小地图朝向）、`tasks/camera_motion.py`（2×3 仿射补偿）。
- **安全熔断**：`tasks/safety_guard.py`（F12/End + 控制台急停、失焦熔断、OS 级键鼠释放、故障快照）。
- **地图与寻路雏形**：`map_frame.py`（HSV 水面/UI 掩膜与参考帧标定）、`tasks/dust_path.py`（A* 网格雏形）。
- **控制台与提权通道**：`console/`（Starlette + WebView2 监控与急停台）、`work/elevated_worker.py`（零 UAC 计划任务提权）。
- **离线评测体系**：`tools/eval.py`、`tools/annotate.py`、`tools/replay.py`、`dataset/splits.json`。
- **历史回放夹具**：`routes/P1–P8.json`（仅保留作测试基准与种子点，不再作为核心导航主链路）。

## 4. 开源参考合规红线（P0-02 调研确认）
- `nikkigallery/Whimbox`（**GPL-3.0**）、`babalae/better-genshin-impact`（**GPL-3.0**）：强传染协议，**仅借鉴架构思想，严禁复制代码**。
- `Baisuyy/BGI-quest-scripts`（**无 LICENSE**）：默认全权利保留，**严禁复制任何脚本或 JSON 数据**。
- `wazgf1f/osprey`（**MIT**）：借鉴其极简 Win32 截屏/输入/`core/safety` 解耦模式，仍保持本项目 `core/` 自主实现。
- 详细档案见 [docs/p0/](file:///C:/Users/Axium/.gemini/antigravity/scratch/infinity-nikki/docs/p0/)。
