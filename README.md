# 无限暖暖 · 独立视觉导航

用小地图定位、规划采集路径，并从录像学习资源点。桌面和命令行共用 `core/`，无需 ok-script、Qt、MCP 或计划任务。实机仅支持 Windows 国服客户端，使用前台画面与键鼠输入，不读取游戏内存或修改游戏文件。

优先使用 **1920×1080（1K）游戏客户区**，保持游戏界面缩放不变。心愿识别、追寻标定、回放及采集回执可直接使用 1080p 客户区原图。已有 960×540 配置可继续离线使用。实机心愿要求 1920×1080 客户区，积分、体力、可选库存及消费数字需使用 1080p 原图重新标定，框坐标仍用 960×540。追寻和自动采集要求客户区为 16:9 且至少 960×540。已通过合成画面测试，尚待国服实机验证。

## 离线地图与回放

使用下方安装步骤准备 Python 3.12 环境后，在项目根目录运行以下命令。已有导出的 HTML 时，可直接用浏览器打开，无需安装依赖。

```sh
python start_nav.py --check-maps --learned-json examples/offline_world.json
python start_gui.py --offline-preview
```

第一条命令只读检查地图和示例点。第二条打开本机页面，可在五个站点间比较绕障路线、播放模拟记录和查看 17 区相对轨迹。导出单文件用 `python start_nav.py --offline-preview cache/navigation.html`，文件名须未被占用。详见[离线预览说明](docs/offline_preview.md)。

在「分区回放」里切换「时间线」，可按跳跃图标闪光、画面上升和飞花滑翔查看 17 区的 638 条候选线索。复核表标为可见 318 条、相悖 320 条，另可筛选缺完整轨迹的 45 条和布灵村的 3 条插片。点击时间可对照原始编号、复核窗口前后读数和主线组末计数。详见[离线预览](docs/offline_preview.md)和[攻略动作复核与本机标定](docs/pursuit_sections.md#攻略动作复核与本机标定)。

## 安装

使用 Python 3.12。在项目根目录打开 PowerShell，创建独立环境。桌面入口需要 Python 自带的 Tcl/Tk。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe start_gui.py
```

桌面默认打开朝夕心愿。主菜单用 ↑、↓ 或 F1、F2、F3 切换朝夕心愿、星光追寻和自动采集。Ctrl+Tab 在任务主页和心愿规划表之间切换。任务主页按所选任务切换绒帽、长发和贝雷帽立绘。人物会自然眨眼，发梢、衣袖和飘带随呼吸摆动。星光追寻还有独立的手腕动作。鼠标经过左侧海报时，人物和侧影会轻微错位。右上角可一键关闭视差、切换动画和背景动效，设置在本次会话内生效。原来的 `start_console.py`、`start_console_app.py` 和 `start_desktop.py` 也会打开此窗口。

点击任务主页上方的“设置”，选择“开始模拟”可用两个示例点离线演练，不连接游戏。实机采集需要单独选择“自动采集”并点击“开始采集”，使用自己的数据库。运行时锁定页面、任务和设置，仍可点击“停止”。实机急停键为 F12 或 End。

## 视觉标定中心

任务主页 → 设置 → 视觉标定中心。先打开 1920×1080 或 960×540 的本地客户区截图，再加载带 `markers` 的 JSON。选择列表项可高亮对应区域。直接拖框能预览单行整数，输入标记名后可保存到新配置，或经确认追加到已加载的配置。请保留被引用的原图。新增标记不会自动生成心愿映射或执行步骤。

运行 `python examples/build_calibration.py cache/calibration-demo` 生成演示文件，目录须尚未创建。打开 `changed.png` 并加载 `markers.json`，检查第 2 项。标定数量是 4，截图是 9，列表应显示冲突。再切换到 `reference.png`，三项均应匹配。

数字预览仅供人工复核。请框住有留白的单行纯数字，避开单位、背景图案和按钮边框。独立识别依赖字形分割和内置字体样本，粘连、描边、特殊字体可能导致误读或无法确认。匹配状态沿用原有视觉模板，数字待核时仍须人工检查。预览不连接游戏，不向执行器传递 OCR 结果。

## 画面驱动的追寻和心愿流程（实验）

[标定、回放与执行指南](docs/visual_flow.md)提供四段合成样例和一段漏拾反例。可按标记验证移动、起跳、漂浮、落地和能力切换，也可识别已标定的六项心愿，按最优方案核对扫荡与泡泡兑换。尚无真实游戏的整条路线和消费确认模板，实机操作需要本地标定。

```powershell
python tools/verify_offline.py cache/check
python examples/build_flows.py cache/demo
python start_flow.py cache/demo/pursuit/profile.json --replay cache/demo/pursuit/frames
python start_flow.py cache/demo/route/profile.json --replay cache/demo/route/frames
python start_flow.py cache/demo/daily/profile.json --replay cache/demo/daily/frames
```

## 按键采集的拾取回执

F3 的普通材料要求同时看见物品轮廓和交互提示。实机按键采集必须[标定独立回执](docs/visual_flow.md#按键采集回执)才能计数。仓库没有附带实机回执。没有回执时仍可能按键，物品消失不会增加采集数，超时会将点位暂时标记为未确认。离线演练使用模拟反馈。

## 星光的追寻 · 跟跑手册

按 F2 进入星光追寻，当前主路线为[心愿洞窟](routes/starlight_pursuit.html#cave)。三段分别为 10、17、13 颗。**洞窟跟跑** 从调查 0/40 开始，先用 [P3 原片生成本地计数模板和可选地标模板](docs/visual_flow.md#心愿洞窟跟跑)。跟跑会提示下一组，加载地标模板后还能在穿洞、爬绳、乘船和炮台等 30 处提示下一步。12 组和 30 处地标已通过同源攻略录像复测，尚未验证国服客户端的洞窟识别，不会自动移动。手册可按帧核对 60 个独立方向键片段、特殊动作和地标，详见[离线模拟](docs/visual_flow.md#从-p3-手柄录像推算键盘操作)。

心愿洞窟的 60 个方向片段中，26 个能从整段攻略里连续认出，13 个同时通过局部和整片检查。手册可筛选两种结果，点帧号核对起止位置或中断原因。[整片复测与只读录制](docs/visual_flow.md#整片复测与只读录制)支持核对本机录制目录，确认经过的片段不会触发按键。

F2 提供 **只读录制** 和 **分段补跑**。从挑战内固定起点交接，依据总数和各段计数选择未满路段。可用小地图辅助平地转向，跨层和补漏依赖逐区标定。[录制、试读截图和模拟补漏](docs/pursuit_sections.md) 可先离线验证。当前没有已验证能全程跑通的实机配置。

已在挑战内时，点 **本地试跑 → 已标定短段**，5 秒内切回游戏。控制台在同一 Python 进程内识别位置并执行相邻动作，按 F12 或 End 急停。目前仅支持[蒂多尼村和落石谷的已标定短段](docs/visual_flow.md#挑战内本地试跑)，需要本机实拍模板。

**本地试跑 → [落石谷连跑](docs/visual_flow.md#落石谷连跑)** 会实际发送键鼠输入。从高台一颗或三颗起步，按小地图反馈左转和接近灰石，确认地标后跳向第二组，六颗时停止。需要落石谷和灰石两组本地模板。已通过离线模拟，尚未实机跑通。

在追寻卡界面，“执行标定路线”会对照标定画面执行输入，须核验区域、拾取和完成画面。点“预选能力”可使用[本地轮盘标定](docs/visual_flow.md)识别当前追寻卡、查找四个轮盘、装备并验证首项能力。仓库不附带真实客户端模板。

在桌面选择“星光追寻”，点击路线名称或“跟跑手册”，或直接打开 [独立 HTML 手册](routes/starlight_pursuit.html)。可按地名、能力或套装名查找 17 个分区、点击时间码跳转和手动勾选。选择地区后可查看换装、节点和地形提示，详见[能力套装核对表](docs/starlight_abilities.md)。浏览器允许本地存储时记录保存在当前浏览器内。

[彤梨咚咚 2026 年 12 月 7 日攻略](https://www.bilibili.com/video/BV1YRkDzdEbM/) 的三个分 P 依次是蒂多尼村、表达之冠和万相境彩魇城。先对照自己游戏里的追寻卡，其他周次可查 [分区合集](https://www.bilibili.com/video/BV1mBDYBAELq/)。提示来自抽样预览帧及字幕，时间为近似值。小红书搜索需要登录，暂未核实笔记。

这三条是手动跟跑提示，未写入自动导航库。17 区的 97 条带地标的跟跑提示见 [JSON 知识库](routes/pursuit.json)，按 segments 顺序跟跑，时间码以各节点的 url 为准，缺省使用分区链接。nodes 仅表示能力解锁条件。位置和阶段需要本地标定。当前仓库的 `maps/wishfield` 与 `maps/star_sea` 为相同星海底图，不能用来标定以上三个区域。自动学习需要与实际区域匹配的独立底图和本地连续录像，少量预览帧无法还原可靠的游戏坐标。

### 追寻路线离线预检

运行 `python tools/check_pursuit.py --plan cache/calibration-review` 生成 17 区标定清单。运行 `python tools/check_pursuit.py --simulate cache/count-check` 验证逐组计数和漏拾停止。已有标定文件用 `--profile` 检查，详见[计数与路线图说明](docs/pursuit_plan.md)。以上命令不连接游戏。

### 离线识别分区与复核录像

本机有完整 17 区参考片时，可运行 `python tools/audit_pursuit_maps.py --video 你的录像.mp4 --report cache/auto.json`，使用新的报告名。用 [路线复核页](routes/pursuit_review.html) 依次载入报告和录像。纪念山地、花焰群岛遗迹区、花田民居另支持计数核对。手册中的「对照」跳转到另一位作者相同组末计数附近，路线可能不同。

### [追寻路线开发计划](docs/pursuit_plan.md)

在手册中选择分区，按提示加载 cache/pursuit 中同名 MP4。点时间可提前两秒跟跑，点计数可暂停核对原片。17 区保留 245 个组末读数，另有 221 个中间读数。counter_frames 使用原片从零开始的帧号，按 fps 换算时间。没有单独读数的序号仍包含在组内。读数所在帧不一定是首次拾取帧。

### 结晶计数与相对轨迹

打开手册选择分区，在「结晶跟跑」中点击时间回看拾取前的画面，点右侧计数核对该组结束时的读数。17 区的 replay 均来自 [分区合集](https://www.bilibili.com/video/BV1mBDYBAELq/) P1–P17，和部分 segments 引用的周常视频分开计时。共 245 组，16 区读到 40/40，乐佳朵街区只读到 38/40。布灵村约 02:15–02:25 提前展示了后段，按回放中的 26/40 接续。菇菇聚落的能力说明插片不连线。

- groups 每项的 first 和 last 是两次人工读数之间的累计编号范围。observed 为读数帧秒数，near 为比较前后计数图像估计的变化时刻，scene 为邻近画面的场景提示。一组可能横跨多个位置，不能当作逐枚拾取确认。
- tracks 每段为 [起始采样序号, x0, y0, x1, y1, ...]，按 hz 换算秒数。852×480 画面中，以小地图特征点光流的反向中位数累加，右、下为正，单位为小地图像素。每段原点独立。低匹配率和已知剪辑处断开，不补线。转镜、缩放、静态图标、传送和遮挡都会引入误差。没有高度、绝对坐标或按键数据，不能交给实机执行器。

## 朝夕心愿规划

选择“朝夕心愿”并进入心愿规划，点击“载入示例”和“计算满奖方案”即可试用。实际使用时填写当天六项心愿、当前积分和现有体力，或导入已保存的 JSON。“读截图”按钮可从本地标定配置和截图填表。桌面页只计算建议，不执行扫荡、兑换或领奖。

| 类型 | 填写方法 |
|---|---|
| 普通任务 | 填完成剩余任务的预计秒数，包括跑图和加载时间 |
| 副本扫荡 | 填完成一次扫荡的秒数和所需体力。仅用于一次扫荡即可完成的心愿 |
| 消耗体力 | 填距离该心愿完成还差多少体力。扫荡和兑换共用这项进度 |
| 已完成 | 当前积分应已包含该项，规划时不会再次加分 |
| 暂不可做 | 当天不能完成或无法估时的心愿会从可选组合中排除 |

每项都要填名称和积分，不适用的字段留空。程序比较达到 500 分所需的时间，最多允许一次扫荡。估时相同时，优先少预留体力，再选步骤少的方案。按剩余体力每 10 点换一份泡泡估算，不补体力。只有满奖依赖兑换时，才将整批兑换耗时计入满奖时间。“可兑份数”填材料库存最多能兑换的份数，留空按体力估计，填 0 表示材料不足。读截图、导入和另存为都会保留这个上限。

也可直接用命令行生成建议。示例使用模拟数据，预计 30 秒达到 500 分，扫荡预留 40 点体力，另可兑换 4 份泡泡，余 7 点。

```bash
python start_daily.py examples/daily_wishes.json
python start_daily.py examples/daily_wishes.json --json
```

## 命令行

以下命令使用已激活环境中的 Python。Linux 可以运行离线演练、视频学习和回归测试。

```bash
python start_nav.py --dry-run --learned-json examples/offline_world.json --goal starlight_pursuit=2 --trace-movement
python -m unittest discover -s tests
```

演练应返回 `COMPLETED` 和 `collections_succeeded=2`。启用录制后，结果中的 `trace_file` 可交给 `python tools/analyze_live_trace.py <文件路径>`。实机轨迹使用单调时钟，演练使用模拟时间。若 `trace_truncated` 为真，文件已达到容量限制。

### 从录像建立自己的点位库

把跑图录像放入 `videos/`，用与录像匹配的地图区域学习。示例中的 `your_region` 要替换为已有匹配底图的区域目录名。未指定 `--map-dir` 时，程序检查 `maps/<区域名>/_manifest.json` 和 `_map-frame.png`，缺图会停止。学习会写入 `data/nav.db` 和 `data/learned_world.json`，不会连接游戏或发送输入。

```bash
python start_nav.py --learn-only --video-dir videos --region your_region --materials starlight_pursuit
```

首次实机使用前请检查学习报告是否有可用资源点。没有可达目标时任务会安全结束并报告 `NO_REACHABLE_TARGETS`。

### Windows 实机

请将 your_region 换成已标定的区域。内置 wishfield 是重复样图，只供离线演练。实机和录像学习会拒绝这张重复底图。登录后让游戏保持前台且无遮挡。先用下列命令检查定位，再开启只读领航，由你手动移动角色。

```powershell
python start_nav.py --probe-live --region your_region
python start_nav.py --assist-mode --region your_region --goal starlight_pursuit=2
```

桌面的“自动采集”模式会发送键鼠输入，按 **F12 或 End** 急停。仅在确认定位和目标正确后使用。默认扫描码后端不需要额外包。可选串口、虚拟手柄后端分别需要 pyserial、vgamepad 和相应设备或驱动。

## 迁移范围

独立入口覆盖导航、采集、轨迹分析、视频学习和数据集抓帧。日常支持手工录入、截图识别和规划，标定后的操作流程可从 start_flow.py 单独运行。剧情、网页面板与 MCP 尚未迁移。仓库的 `legacy/` 只用于查阅旧代码，可以从独立安装中完全省略。旧版完整快照对应 `1761e5b`。
