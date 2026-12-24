# 星光追寻的固定起点补跑

适用于已经进入挑战、能回到固定地标的角色。程序按各段未满数量选择路线，每段都需要从起点可达和可返回。它知道哪段少了几颗，单凭 39/40 无法推断最后一颗的坐标。未满段需要设计能覆盖该段的路线。

**当前可用范围**　可录制、提取有定位的平地折线、标定数字和地标、单图试读、预检及回放。真实分区还需要完整往返动作、各进度模板和完成画面。遇到无法识别的落点会松键停止。文中模拟结果不能作为实机成功次数。

## 攻略动作复核与本机标定

现有「地图与回放 → 分区回放」内置动作时间线，可直接离线查看。要复核原片或重建报告，将本地 BV1mBDYBAELq 的 17 个 852×480 原片放在同一目录，保留 `BV1mBDYBAELq_p1.mp4` 至 `BV1mBDYBAELq_p17.mp4` 的文件名。只处理落石谷时可追加 `--area 落石谷`，仍需 P16 提供跳跃按钮模板。分析飞花分区还需 P6 的图标模板。不要混用其他攻略的时间码。

```powershell
.venv\Scripts\python.exe tools/infer_pursuit.py --source cache/pursuit --out cache/actions-new
```

打开输出目录中的 `index.html`，选择分区，点击事件可提前一秒回看原片。该页引用本机视频路径，留在本地使用。各分 P 的 JSON 提供复核编号、秒数、目标组和独立小地图段。没有完整轨迹覆盖的事件保留空段号。折线方向来自已有相对轨迹，无法确定具体按键、鼠标量和世界坐标。全量分析另生成 `pursuit_cues.json`，可与仓库 `routes/` 中同名数据比较。

| 线索 | 识别依据 | 复核重点 |
| --- | --- | --- |
| `jump` | 跳跃图标定位后出现局部金色闪光 | 核对当时形态及角色是否实际离地 |
| `rise` | 两侧背景连续向下移动 | 排除弹床、织梦网和镜头俯仰 |
| `glide` | 连续亮白的飞花图标并排除可用时的金色外圈 | 复核是否已经展开。能力须用本机图标和已装备状态核验，穿搭不参与 |

三种线索可能重叠。638 条中有 136 次图标闪光、490 段画面上升、12 段飞花候选。不同手柄界面可能缺少对应图标，未检出时仍需复核。乐佳朵街区只覆盖到 38/40。

原片复核页保留原始编号。[已抽检的批次](gemini-pursuit.md#已抽检的批次与修订)中，确认的被动弹升、地面跑动、按键栏误报和布灵村的后段插片由 `tools/calibrate_sections.py` 按分 P 及原片时间排除。其余候选仍须人工确认，不能直接用复核表发出输入。

核对过原片和本机地标后，可在下文的标定命令中追加 `--evidence cache/actions-new/BV1mBDYBAELq_p6.json --video-step 1 steps start rock 1 jump W`。此示例把落石谷第 1 条线索（8.3 秒）关联到第一段起点至矮石的前跳，需提前标定 `start`、`rock`。方向由复核者指定，原地填 `-`。仅支持把上升或跳跃图标线索关联到 `jump`，飞花线索关联到 `glide`。同一路径按时间递增并衔接地标。视频不提供按住时长，草稿的 1.2 秒是待实测的超时值。飞花操作还需补齐本机已装备标记和按键绑定。保留 `draft`，直到完成原有全部预检和回放。

遇到相同总数在不同背景下识别不稳定时，先用 `--sample` 给出完整分段样本，再用 `--count-variant cache/rock.png 0` 补充同框同数值的截图。每份样本沿用原识别阈值，并复核各段之和。可用 `--blocked cache/invite.png 327 253 66 18` 标定联机邀请等禁止操作的区域。

## 落石谷前九颗连续回放

只需合集 P6 原片（852×480、30 fps）。使用新的报告名，从调查开启后的第 225 帧（7.5 秒）开始逐帧读取，到确认第九颗为止。此工具没有游戏输入接口。

```powershell
.venv\Scripts\python.exe tools/replay_valley.py cache/pursuit/BV1mBDYBAELq_p6.mp4 --report cache/valley-nine.json
```

- `readings` 列出从 0 到 9 的连续双帧读数。缺帧、跳数、倒退或超时会中止。原片在 19.233 秒确认第九颗。
- `gates` 列出十步的到达时间。地标要同时匹配场景、小地图和计数，地标参考帧本身不计入命中。三、六、九颗仅作为进度检查，九颗的连续验收在 19.267 秒完成。
- `guide_turns` 用小地图视野扇形复核原片两段左转，从有效首帧到末帧分别测得约 84° 和 105°。视野边界不清或方向不符会停止。角度只反映原片中可测的部分，本机视角和鼠标灵敏度须单独核验。
- `proposed_inputs` 记录七个假设动作及发起帧号。触网后由织梦网弹升，等到高台画面通过验证才继续，不追加跳跃。十步中有三次 `wait`，只有两次转向标记为 `camera_unverified`。原片同时用于提取模板和回放，画面不会响应动作。时间只表示程序何时满足判定条件，不能直接当成实机按键时序。

[落石谷连跑](visual_flow.md#落石谷连跑)用本机截图判断高台到灰石的转向和位置。织梦网至高台、六颗后的第二次转向和最后三颗尚未接通实机动作。

## 先跑一个不接游戏的例子

在项目根目录使用 .venv 的 Python 3.12。每次指定新的输出目录和报告名。

```powershell
.\.venv\Scripts\Activate.ps1
python examples/build_pursuit_sections.py cache/demo39 --initial 14 15 10 --miss-once
python tools/check_pursuit.py --profile cache/demo39/profile.json
python start_flow.py cache/demo39/profile.json --scan cache/demo39/frames/0000.png
python start_flow.py cache/demo39/profile.json --replay cache/demo39/frames --report cache/demo39/run.json
```

预期首帧为 39/40，下一段为 2。第一次去程模拟漏拾，回起点复核后再走第二段。报告含模拟输入 W、S、W 和最终验收记录。去掉 `--miss-once` 可直接成功。也可把初始值改成 `0 0 0` 或其他合法组合。样例带 `simulation: true`，仅供离线回放。

## 从当期能进的分区取样

1. 保持固定界面缩放、16:9 客户区，推荐 1920×1080。手动进挑战，在可重复到达的位置摆好朝向和镜头。记下本区分段上限和当前各段读数。
2. 按 F2 → 攻略与跟跑 → **只读录制**，选择分区、时长和目标帧率，确认后 5 秒内切回游戏，手动跑。没有对应的独立底图就保留“只存画面”。按 F12 或 End 提前结束。每次录到新的 `cache/pursuit-recordings/<分区>-<时间>/`。默认每秒 5 帧，核对[洞窟动作时序](visual_flow.md#整片复测与只读录制)可选每秒 10 帧，命令行对应 `--hz 10`。截图占用空间约翻倍，实际间隔以 `frames/timestamps.json` 为准。录制只读前台客户区，不记录玩家按键。底部 65 行被遮挡，其他区域仍可能含个人信息，请留在本机。
3. 多留一些起点、各段去程终点、回起点、不同读数、落点和完成画面的清晰帧。录制器输出的 `draft.json` 包含帧名、相对秒数、可信位置与朝向、保留帧号和折线。没有可靠定位的帧仍可用于标定画面。一次手动跟跑不包含漏拾后的返回动作，需另外采样。
4. 需要更密的起跳与落地画面时，可用原有 `python start_flow.py --record cache/jump-01 --seconds 10` 单独录短段。该命令会保存完整客户区标准帧，注意隐私。

以下假设录制目录是 `cache/my-run`，命令行也可直接指定目录。

```powershell
python tools/record_pursuit.py --area 蒂多尼村 --record cache/my-run --seconds 120
```

## 标定和单图检查

三行布局可用批量工具。示例取第 0 帧为固定起点，按实际画面更换计数、帧号和地标框。数字按三段顺序填写，总数由三段求和。可多次给出 `--sample 图片 一段 二段 三段` 和 `--landmark 名称 图片 x y 宽 高`。同一读数保留第一份模板，其余样本用于交叉核对。首次至少提供 `start`。有完整本机蒂多尼村试跑模板时，可用 `--village-local` 代替手工输入本区五个地标。

```powershell
python tools/calibrate_sections.py --area 蒂多尼村 --capacities 14 16 10 --sample cache/my-run/frames/00000.png 0 0 0 --landmark start cache/my-run/frames/00000.png 208 170 130 67 --out cache/my-run/profile-draft.json
python start_flow.py cache/my-run/profile-draft.json --scan cache/my-run/frames/00001.png
```

用另一张截图检查 `at_start`、`total`、`parts`、`next_section` 和 `landmarks`。检查其他地标时 `at_start` 应为假。单图试读只检查画面，不能证明动作可走。标错数字会导致错误决策，请逐张对照游戏读数。

批量工具使用已观察到的三行布局，坐标基于 960×540。若 UI 变动或行数不同，使用“设置 → 视觉标定中心”按实际像素框选。每个标记格式为 `[相对图片路径, x, y, 宽, 高]`。同一字段不同数值必须使用同一个框，各计数框互不重叠。保留原图。

| 配置项 | 需要准备的内容 |
| --- | --- |
| `pursuit.area` | 追寻手册中的分区名称 |
| `hud`、`start`、`finish` | 分别指向挑战任务栏、固定起点、独立的完成画面标记 |
| `blocked` | 禁止继续操作的弹窗标记列表，例如联机邀请 |
| `count/0` … `count/40` | 总数的不同读数，包含可能的双位数范围 |
| `part/1/0` … `part/1/14` | 第一段从零到满的读数。第二段、第三段按各自上限标定 |
| `trial_vision` 和 `landmarks` | 批量工具启用白字笔画匹配。每个地标配对小地图，例如 `{"start":"map/start"}`，地标允许偏移 8 像素。关闭时沿用原来的严格模板 |
| `equipped`、`unlocked` | 能力名、节点名到状态标记的映射。能力与穿搭分开，按手册核对首项已装备能力和所需节点。途中使用能力前也要在 `before` 指定已装备标记 |

预检会列出 `missing_counts`。分段执行至少需要每个字段的满额和一种未满读数。要覆盖任意进度，需补齐整个范围。模板缺失、多个读数同时匹配或数字相加不一致时不猜数。

## 连接动作

保留原始草稿，另存工作副本。在 `pursuit.sections` 中按游戏路段顺序添加去程 `steps`、回程 `back` 和可选的跌落恢复 `recover`。下面是一段的格式示意，实际动作与方向需要实测。其余段也要填好，上限合计 40。

```json
{
  "capacity": 14,
  "steps": [
    {"action":"move", "direction":"W", "before":["start"], "after":["slope"], "timeout":1.45}
  ],
  "back": [
    {"action":"move", "direction":"S", "before":["slope"], "after":["start"], "timeout":1.5}
  ],
  "recover": [
    {"action":"move", "direction":"A", "before":["known_landing"], "after":["start"], "timeout":1}
  ]
}
```

每步均核对前后画面。可用 [原有动作](visual_flow.md) 的移动、转向、跳跃、滑翔、能力、按键、点击和等待。能力键放在顶层 `bindings`。分段模式要求挑战 HUD 持续可见，不自动操作追寻卡或轮盘。去程超时只在有独立落点标记时尝试恢复。失焦、急停、读数倒退、拦截弹窗和坐标失信均直接停。无全局通关时限，每步有时限，连续无进展默认 2 次后停止，`max_no_progress` 可调 1 至 5。

### 可选的平地坐标导航

有与现场匹配的独立底图时，在录制对话框选中它，或重新分析录制帧。下面的地图名、帧号仅演示参数。先核实区域，勿拿相邻分区底图代用。

```powershell
python tools/record_pursuit.py --area 蒂多尼村 --frames cache/my-run/frames --region 地图目录名 --pin 12 54 --cut 55 --tolerance 1 --out cache/my-run/edited.json
```

帧号从 0 开始。`--pin` 保留可信帧，`--cut` 从指定帧另起一段。失去定位、帧间隔超过 0.75 秒和位置异常跳变都会分段。手动在起跳、滑翔、弹床和楼层变化处断开。检查折线没有切墙或穿过高差。

给标定命令追加 `--recording cache/my-run/edited.json --walk 1 steps start slope 12 54` 可把同一连续段内的保留帧 12 至 54 转成 `navigate` 动作。需要同时标定 start 和 slope。回程按实际录制顺序独立指定 `--walk 1 back slope start 起帧 末帧`。草稿中的 `pursuit.navigation` 包含底图及坐标变换签名，需填入实测 `pixels_per_degree` 和世界坐标单位的 `radius`。底图变化后要重新复核。

程序会先确认起点，再通过小地图位置和朝向做小幅转向，朝向对齐才向前。每个点需要连续两帧进入半径，最后核对地标。只用于已复核的平地路段，不能判断同一平面坐标的不同楼层。

## 验收顺序

1. 用 `python tools/check_pursuit.py --profile 路线.json` 预检所有路段。用 `python start_flow.py 路线.json --replay 回放帧目录 --report 新报告.json` 检查独立回放。回放会按同目录的时间戳计时，缺省每秒 20 帧。回放不会响应模拟输入改变画面，测试补漏需要包含实际回程的帧序列。
2. 只在复核过全部动作和模板的实机配置副本中移除 `draft`。合成样例禁止用于实机。按 F2 → 自动操作 → **分段补跑** 选择配置，5 秒内切回游戏的固定起点。该入口会发送键鼠输入。F12 或 End 急停。
3. 已满段跳过。每次回到起点后重新读数。途中看到满额立即松键，需要连续两帧 40/40 和连续两帧完成画面，两种证据可先后出现。启动前已满不算一次成功。
4. 真实首区需从固定起点零接管跑完并另验难段、漏拾和恢复。保留进度的回起点重复跑只算分段练习，独立挑战结果单独统计。
