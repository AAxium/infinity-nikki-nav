# 星光追寻和心愿的画面标定

`start_flow.py` 使用前台画面中固定位置的图标、文字或地标作为操作条件。随包提供四段可重建的**合成回放**，未提供已校准的国服实机路线、能力键位或消费确认模板。已有手册的 17 区攻略仍供人工参考。

## 先跑离线样例

以下命令从项目根目录运行。生成目录需为空且尚未创建。样例带有 `simulation` 标志，实机模式拒绝执行。

```powershell
python examples/build_flows.py cache/demo
python start_flow.py cache/demo/pursuit/profile.json --replay cache/demo/pursuit/frames
python start_flow.py cache/demo/route/profile.json --replay cache/demo/route/frames
python start_flow.py cache/demo/daily/profile.json --replay cache/demo/daily/frames
python start_flow.py cache/demo/daily/profile.json --scan cache/demo/daily/frames/000.png
```

也可在桌面“朝夕心愿”页点“读截图”，依次选 `cache/demo/daily/profile.json` 和 `cache/demo/daily/frames/000.png`。识别后会填表计算，不向游戏发送输入。示例从 100 分出发，扫荡和拍照后预计达到 500 分，87 体力中 40 用于一次扫荡，40 兑换 4 份闪亮泡泡，剩 7。

## 1080p 实机预检

- 实机心愿要求 1920×1080 游戏客户区。积分、体力、库存（如配置）和计划涉及的 `count/`、`cost/`、`balance/` 标记均须使用 `--capture 文件名.png --1080p` 获取原图。录制默认输出 960×540，仅供普通标定与回放。
- 数字模板请紧框完整数值，避开动画。程序核对已标定的数值，不能读取未见过的数字。即使大部分背景相同，局部笔画差异过大也会拒绝。轻微偏移或模糊可能导致停止，应重新核对 UI 缩放和标定。标错数字含义或漏框数字仍可能误识别。
- 消费前后的余额模板必须可区分，点击前禁止出现预期新余额，点击后禁止继续显示旧余额。若结算动画仍显示旧值，流程会停止，请先人工确认交易结果。
- 追寻与自动采集要求 16:9 且至少 960×540。尺寸检查不检测画面内黑边、遮挡、游戏 UI 缩放或实际套装。已装备模板须独立于路线卡、轮盘页、能力图标、就绪及换装地标。

## 采集和标记

在 Windows 国服客户端中固定分辨率、界面缩放和视角。运行采集命令后有 5 秒切回游戏。保持窗口在前台且无遮挡。默认截图和录制保存 960×540 PNG。单张截图可加 `--1080p` 保存原始 1920×1080 PNG。画面可能包含账号信息，建议保留在本机忽略目录 `cache/` 下。

```powershell
python start_flow.py --record cache/run01 --seconds 10
python tools/mark_flow.py cache/route.json cache/run01/00000.png
python start_flow.py --capture cache/wishes.png --1080p
python tools/mark_flow.py cache/wishes.json cache/wishes.png --wishes cache/today.json
```

- 录制目标为每秒 20 帧，单次 1 至 30 秒。每次使用新目录。实际速度受机器和写盘速度影响。回放按文件名顺序读取 PNG，每帧按 50 毫秒估算。
优先使用 1920×1080 游戏客户区，尺寸不含标题栏、边框和桌面。显示器为 1080p 时，带标题栏的窗口可能达不到这个尺寸。`--1080p` 会检查实际客户区尺寸，尺寸不符时报告宽高并停止保存。去掉该参数可使用默认截图模式。

标定、心愿读图、PNG 回放和拾取回执都接受 1920×1080 原图与 960×540 图片。普通标记使用与前台采集相同的面积插值缩至 960×540。心愿数字在参考图和输入均为 1080p 时直接比对原始像素。拖框工具直接显示缩小后的图，配置内所有坐标仍以 960×540 为准。手工填写时，原图矩形 `[1800,980,112,80]` 对应 `[900,490,56,40]`。请使用无黑边的完整客户区，保持界面布局一致。

- 标定工具支持拖框、退格撤销、回车保存、Esc 放弃。无需裁图。每个标记在 JSON 中记录为 `[参考图相对路径, x, y, 宽, 高]`。保留原图，框取至少 8×8 像素的独特区域，避开动态背景。重复运行可追加不同名称的标记。
- `cache/today.json` 是先在桌面按同一张截图手填并另存的六项心愿。按提示依次框出当前积分、现有体力和六条完整心愿。截图须同时看清八个字段。若 JSON 含 `stock_units`（包括 0），在最后另框第九项“可兑份数”，不得复用前八项。截图没有显示库存时，请另存不含该字段的标定用 JSON，规划将按体力估算。不同心愿、数字和状态需要新的样本，使用不同截图文件名追加。仅能识别已标定组合，无法推断新文字、估时或跨页信息。
- 实机截屏须用项目的前台采集接口。标定工具本身只加载本地文件。匹配在原位置检查颜色误差和图像相关度。未识别或出现冲突时停止，应检查模板、UI 缩放、进度与当前画面。

## 星光追寻前预选能力套装

同一能力可以使用不同穿搭。按能力名在 icons 和 equipped 分别标定轮盘图标和当前能力状态，均可用多个标记名组成的列表。只截取能力 UI，不包含人物或衣服。若当前能力已经匹配，跳过轮盘。不同能力同时显示为当前能力时停止核对。

任务主页按 F2，点“识别路线并预选能力”，选择本地实机 JSON 后在 5 秒内切回游戏。让当前追寻卡的路线名称清晰可见。此按钮只负责预选。另一个“执行标定路线”按钮会按配置实际输入。F12、End 或“停止”可中断。此操作可能实际改变当前装备，不改写轮盘配置。

根据[路线资料](starlight_abilities.md)整理的 17 条路线使用顺序见 `tasks/pursuit.py`。程序先匹配卡片，只预选第一项。菇菇聚落先选变大，蜗牛农场先选黏黏爪，花田民居先选飞花滑翔。其余能力留给途中切换。没有明确套装要求的路线保持原装备。路线名、轮盘页、图标和选中状态都需要你自己客户端的模板。程序不会识别没有标定过的文字。

用上面的截图和拖框工具把标记写到同一 JSON 的 `markers`。另加以下顶层字段。这里的键位、槽位数量和标记名仅为格式示例，按实际游戏设置填写，不能直接当作实机配置。

```json
{
  "pursuit": {
    "cards": {"card_farm": "蜗牛农场", "card_valley": "落石谷"},
    "pages": ["page1", "page2", "page3", "page4"],
    "slots": ["north", "east", "south", "west"],
    "icons": {"黏黏爪": "claw_icon", "飞花滑翔": "flower_icon"},
    "equipped": {"黏黏爪": "claw_hud", "飞花滑翔": "flower_hud"},
    "open": {"key": "TAB"},
    "hold": true,
    "next": {"target": "next_button"}
  }
}
```

- `cards` 框当前选中的卡片标题，避免框到整张列表。`pages` 分别框四页独有的选中标识。若有翻页动画，建议用 `loaded` 指向加载完才可见的稳定标记。
- `slots` 列出每个槽位的中心标记。四个轮盘应共用相同布局。`icons` 框对应能力图标，中心对齐，裁掉高亮边框和背景。程序会将图标模板逐一移到每个槽位中心比对，重新排列套装后不用改槽位编号。只会选择当前页唯一匹配的图标。
- `equipped` 框轮盘关闭后能确认当前套装的 HUD。已装备会跳过。未装备时从当前页起最多翻三次，要求每次进入不同页，选中后确认轮盘消失且 HUD 匹配。失败时停止，可能需要手动关轮盘和核对当前装备。
- `open` 和 `next` 支持 `{"key":"E"}` 一类已支持按键，或 `{"target":"按钮标记"}` 点击。只有按住键显示轮盘时才设 `hold` 为 true。当前选择方式为点击图标后释放按键。翻页需要能循环访问四页。
- 默认要求开轮盘前还能读到卡片。若需先退出卡片，在 `pursuit` 内加 `"ready":"hud"` 以及 `"enter":{"蜗牛农场":[{"action":"key","key":"ESC","before":["card_farm"],"after":["hud"]}]}`。逐路线标定，退出步骤只允许按键、点击和等待。
- 要接着执行已标定路线，在 `pursuit.steps` 下按路线名配置步骤数组，用 `python start_flow.py 配置.json --live`。先核对路线与步骤，预选成功后才执行首步。只配置 `pursuit` 时不需要旧的顶层 `route`。旧版 `route` 和通用自动采集不会自动套用本流程。

## 配置短路线

在生成的 `markers` 同级增加 `bindings` 和 `route`。以下按键仅作格式示例，需按自己的游戏快捷键和实际解锁情况配置。

```json
{
  "bindings": {"漂浮": {"ability": "2", "glide": "SPACE"}, "变小": "3"},
  "route": [
    {"action":"move","direction":"W","before":["起点"],"after":["平台边沿"],"timeout":2},
    {"action":"jump","direction":"W","before":["平台边沿"],"after":["已离地"]},
    {"action":"glide","ability":"漂浮","direction":"W","before":["已离地"],"after":["漂浮中"]},
    {"action":"wait","before":["漂浮中"],"after":["已落地"]},
    {"action":"ability","ability":"变小","before":["洞口","正常体型"],"after":["洞口","已变小"]}
  ]
}
```

每个条件列表里的所有标记要连续两帧同时出现。每步只触发一次，成功后释放方向键。默认每次等待 3 秒，带方向的动作最多 5 秒，其余最多 20 秒。方向支持 W、A、S、D。按键是短按。可通过 `key` 动作的 `key` 字段指定 F 等交互键。点击用 `click` 的 `target` 指定前置标记，点击其中心。

`ability` 支持漂浮、飞花滑翔、变小、变大、黏黏爪，已符合目标状态时跳过。切换与使用若是不同按键，可分步骤配置。`glide` 只接受漂浮或飞花滑翔。需要瞄准、持续拖动、打开轮盘或长按的能力不能仅靠一个键完成。落点依赖已知地标，尚无任意地形的落点预测、相机纠偏和偏航重规划。

## 配置日常执行

查看生成的 `cache/demo/daily/profile.json` 中的 `recipes`。只使用亲自核验过的本地配置。每个操作列表都从上一动作结束的界面开始，需包含实际的界面导航和选择数量步骤。普通步骤仅支持 `key`、`click` 和 `wait`。配置决定每次点击位置，程序无法理解任意按钮实际含义，禁止加入补充体力、付费或其他消耗步骤。

| 操作列表名称 | 画面要求 |
| --- | --- |
| `task/心愿名称` | 普通任务操作与完成判据 |
| `sweep/心愿名称` | 仅选中最优方案内的一次扫荡。末步点击前还要匹配 `item/心愿名称`、`count/1`、`cost/所需体力` 和 `balance/当前体力` |
| `bubbles/闪亮泡泡` | 仅兑换整份，末步点击前还要匹配 `item/闪亮泡泡`、`count/份数`、`cost/消耗体力`、`balance/当前体力` |
| `return` | 可选，返回心愿页。执行了任意任务后，最后一步还需匹配 `full_reward` 满奖标记 |

数字直接写十进制，例如 `balance/87`。两类消费后都检查新余额和配置中的成功标记，缺少模板会在开始前报错。即使已经满奖，仍按现有设置将可用整份体力换泡泡。确认超时也可能已扣体力，程序不会自动重试，请核对游戏内余额。当前没有自动领奖功能。

## 验证与运行

先在另一段画面上回放，检查输出的动作顺序和标记。回放只验证识别与决策，不证明真实按键效果。实机会发送输入，按 F12 或 End 停止。失焦、窗口变化、匹配超时会中止流程。实机入口分开，桌面原有“自动采集”不会自动执行这些配置。

```powershell
python start_flow.py cache/route.json --replay cache/run01
python start_flow.py cache/route.json --live
python start_flow.py cache/wishes.json --live-daily
```

## 追寻执行与离线验收

在项目根目录运行以下命令。输出目录必须是新目录。

```powershell
python tools/verify_offline.py cache/check
python tools/replay_video.py videos/run.mp4 cache/input --start 5 --seconds 30
python start_flow.py cache/my-profile.json --replay cache/input --report cache/run-report.json
```

第一条命令可独立运行。它生成移动与变身、心愿、蜗牛农场预选、落石谷跨层和落石谷漏拾五组用例。最后一组预期停止，查看 summary.json 的 as_expected 和各目录的 result.json。日志包含帧号、模拟输入和失败原因。另两条命令演示使用自有无黑边 16∶9 录像和本地标定文件，原视频至少 20 FPS。回放只检验已有画面与预期输入序列，无法证明输入导致了下一帧。

### 从预选到跑图

F2 下“识别路线并预选能力”只做准备。“执行标定路线”会产生游戏输入，必须提供所识别卡片的 steps 或 graphs。F3 输入星光追寻目标会转到 F2，不按通用资源配额启动。命令行使用 start_flow.py，普通采集命令拒绝实机追寻目标。实机切换、跑图、消费尚未验证。

- 每条可执行路线须配置 `pursuit.checks[路线名]`。region 是该区域的可辨地标，pickup 是本段新增拾取后的明确计数或反馈，finish 是独立完成提示。三者分别标定。出发前后两项必须未出现，结束时两项必须同时稳定出现。仅有距离、落地或步骤结束都不计完成。尚不能处理拾取与结算分屏的场景。
- 菇菇聚落还要在 checks 中填“黏黏爪拖拽”对应的已解锁画面标记。节点状态必须能在准备阶段核对。没有节点画面时不会自动解锁。
- 同能力多套服装可把 icons 和 equipped 各自的值写成标记名数组，任一模板命中即可。每页多个槽位命中仍会停止。轮盘有加载动画时应标定 loaded。翻页后至少稳定 130 毫秒，无 loaded 标记时至少 240 毫秒。等待上限为 3 秒。
- 中途需换装时，在 pursuit.switch_at 中按能力名指定换装地标。在步骤数组中插入 `{"action":"equip","ability":"变小","before":["洞口"],"after":["已装备变小"]}`。实际变身另用 ability，可加入 `"form":["正常","变小中"]`，两标记还须分别出现在 before 和 after。解除时反过来填写。按键只从 bindings 中读取。
- `pursuit.graphs[路线名]` 使用有向边，参照生成的 valley/profile.json。nodes 记录 xyz、floor 和独立画面标记 marker。坐标使用同一单位，示例数值只表示合成场景。edges 含 from、to、kind、steps 和可选正代价 cost。支持 walk、jump、glide、drop、stairs、lift、zipline。平移不能跨层，跳跃爬升受 max_jump 限制。每条边的首步必须验证起点，末步必须验证落点。
- 图路线按代价选择可达路径。每段开始前重新匹配唯一地标，重复启动要经过卡片和区域复核，从已识别节点续跑。移动、跳跃、等待超时后释放按键，暂时避开该边，最多两次重新定位。没有替代路线或无法确定楼层时停止。未实现从单目画面反推任意场景高度。固定 steps 路线不自动续跑。

### 日常配置升级

普通任务按耗时升序、同耗时积分降序排入组合。可用整数 stock_units 限制材料库存可兑换份数，截图配置可用同名的标记到份数映射。不填时规划仍按体力估计。旧的日常实机配置需在 recipes 内加 `"blocked":["refill","stock/low"]`，分别标定补充体力和材料不足。兑换前必须标定 stock/ready 证明材料足够。触发拦截、余额未变、费用或数量不符均停止，不重发消费确认。桌面心愿页只规划。

### 资料范围

资料来自彤梨咚咚的 [17 区攻略](https://www.bilibili.com/video/BV1mBDYBAELq/)、[12 月 7 日攻略](https://www.bilibili.com/video/BV1YRkDzdEbM/) 的公开预览及字幕，套装能力与获取途径参考 [BWIKI 图鉴](https://wiki.biligame.com/wxnn/套装图鉴)。小红书公开搜索没有返回可核验笔记。routes/pursuit.json 保存三个地区的分区关系、技能、节点和 69 条带来源的提示。conditional 表示可选或失误补救，不作为固定换装顺序。更新时间码后运行 `python tools/sync_pursuit.py` 同步离线手册。攻略时间仅用于定位视频，不作为操作延时或坐标。

## 按键采集回执

在 `configs/collectible_profiles.json` 的具体材料条目内增加 `receipt`。以下是假设采集星尘后出现“星尘 ×2”提示的格式示例，坐标须按本机界面标定。

```json
{
  "receipt": {
    "file": "receipts/stardust-2.png",
    "rect": [10, 12, 180, 45],
    "quantity": 2
  }
}
```

- 图片路径相对于配置文件目录。用 1920×1080 或 960×540 截图，矩形在 960×540 画幅上按左、上、宽、高填写，至少 8 × 8。框内要有清晰的材料名和数量，避开常驻图标、可交互提示和会移动的背景。
- `quantity` 是模板中的实际增量。当前每种材料支持一个固定数量的回执模板，不识别任意数字。不同数量或其他材料的截图必须用作不匹配反例。
- 开始交互前等待旧回执消失。看到物品及交互提示才发送 F。新回执连续匹配两帧才按模板数量计数。交互提示消失后不再重按，按键后等待两秒仍无确认则记录 PICKUP_UNCONFIRMED。黑屏和过曝会中止本次交互。离线演练使用独立的模拟开关。
- 配置不含截图时不会按预计产量记账。请先核对自己的截图和坐标再实机使用。

## 预选与执行的区别

默认执行追寻路线。缺少匹配的步骤或路线图时，在打开轮盘前停止。仅需预选时为追寻配置显式加 `--prepare-only`，可搭配 `--replay` 或 `--live`。实机预选会操作轮盘。报告中的 `passed` 只表示请求的阶段成功，`stage` 区分 `prepared`、`completed`、`failed`。

```bash
python start_flow.py cache/demo/pursuit/profile.json --replay cache/demo/pursuit/frames --prepare-only --report cache/prepare.json
```

区域、拾取和完成要使用独立画面标记。复用同一块图、仅裁掉少量边缘或换名会在输入前被拒绝。实际标定仍应分别遮挡拾取和完成标记，确认任一缺失时都不能通过。

心愿流程会保护所有已配置的扫荡和兑换确认按钮。普通任务、返回步骤及消费前的导航不能复用这些模板，确认画面可见时也不能发送普通按键或点击。只有按计划生成的消费末步可在核对物品、数量、费用和余额后点击。配置仍需人工核实，程序无法推断从未标定的按钮含义。
