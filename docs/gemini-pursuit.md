# 星光的追寻 · Gemini 离线交接单

**当前交付物是有时间码的复核表。** Codex 用它决定哪些动作值得接入本地试跑。每批只交一张表和一份简报，结论要能回到原片复查。工作边界见 [GEMINI.md](../GEMINI.md)。

## 先做哪一批

| 顺序 | 范围 | 要交回的内容 |
| --- | --- | --- |
| 1 | P6 落石谷，事件 1–8 | 核对前九颗和首次飞花。标出上矮石、织梦网弹起、高台落地、三颗与六颗后的转向、灰石和蓝花附近的可见地标 |
| 2 | P6 事件 9–26 和片尾 | 复核第二锚点、篷布、风圈、第三锚点、28 颗后回头和终点。最后一条线索在 109.7 秒结束，继续看到 116 秒的组末读数 |
| 3 | P16 蒂多尼村，事件 1–21 | 复核坡口至木栏之间缺少的转向证据，区分已知的横移和前进段 |
| 4 | 其余 15 区按分 P 升序 | 每区一批。优先列出丢失轨迹、计数不连续和能力图标不清的位置。P9 留意提前展示的后段，P10 留意说明插片，P15 仅有 38/40 的原片证据 |

以 **分 P + 原始事件 id** 定位，不按结晶数重排。每批先读已有 `summary.md` 和 `review.csv`，保留完成项。新素材或候选时间发生变化时开新批次，列出受影响的 id。不能直接沿用旧编号的结论。

### 首批如何判定

| 原始 id | 原片秒数 | 复核重点 |
| --- | --- | --- |
| 1–3 | 8.3–10.6 | 将画面上升与可见的起跳、弹网、落脚分开记录。前两条缺轨迹段号，保持空白 |
| 4–5 | 14.0–16.2 | 在前后各多看约两秒。核对高台转向、灰石上的三颗紫球和第二组收齐时的计数 |
| 6–7 | 17.7–18.6 | 核对左转、蓝花、最后三颗及落脚点。区分镜头俯仰和角色离地 |
| 8 | 20.1–22.9 | 原片 19.2 秒已显示九颗，19.6 秒画面可见飞花展开，20.1 秒检测器才报出飞花线索。保留原始 `target=9` 和时间码 |

基线 `7692a35` 已通过 P6 前九颗同源原片回放。本机静帧可区分高台三颗、对准灰石时的三颗和岩台六颗。用户手动收过 40 颗。**程序尚未实机自动跑完这条路线。** 织梦网到高台、两次转向和六至九颗需要补证据。不要让用户为核对视频再跑一遍。

## 文件和环境

在含 `tools/replay_valley.py` 的项目根目录打开 PowerShell 7。当前主工作区为用户目录下的 `Documents/ChatGPT/infinity-nikki-nav`。本任务只读取另一份 `nikki-nav-dev` 的缓存素材。先记下实际版本和已有改动。不要清理或提交他人的文件。

```powershell
git status -sb
git rev-parse --short HEAD
$py = '.\.venv\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
& $py --version
$videos = Join-Path $env:USERPROFILE 'orca/workspaces/infinity-nikki-nav/nikki-nav-dev/cache/pursuit'
$reports = 'cache/pursuit-actions-v2'
$work = 'cache/gemini/7692a35'
$batch = "$work/p06-001-008"
```

| 来源 | 用途 |
| --- | --- |
| `routes/pursuit.json` | `routes[区名].replay` 中的分 P、分组、计数时间和独立轨迹。能力和节点在分区条目中 |
| `routes/pursuit_cues.json` | 各区 `part` 和按原始顺序排列的 `events`，从 1 开始编号 |
| `routes/pursuit_cue_reviews.json` | 已整合的复核结果。每行依次为原编号、类型、起秒、止秒、表中结论、复核窗口前后计数。仅用于离线预览 |
| `$reports/BV1mBDYBAELq_p6.json`、`$reports/index.html` | 已生成的动作候选及本机复核页。点击事件回看原片，其他区替换分 P 号 |
| `$videos/BV1mBDYBAELq_p6.mp4` | 落石谷原片。只用同一合集、同一分 P 的时间轴。不能混用周常攻略 |
| `$work/codex-check/valley-nine.json` | 修正后的前九颗回放。织梦网弹升只等落地，两次转向标记为 `camera_unverified`。早期 `$reports/valley-nine.json` 多假设了一次跳跃 |
| `$work/templates/p06.csv`、`$batch/review.csv` | 本机预填的全区模板和首批工作表。只填写工作表。所有 `cache/` 文件仅在本机，不随 Git 分发 |

## 逐条填写

1. 先核对分 P、事件编号、类型和起止秒数。每条前后各看约两秒，必要时扩到最近一次稳定读数。遇到剪辑或轨迹中断就分开记，禁止跨缺口补线。
2. 保留前九列 `source,area,id,kind,start,end,segment,target,scene`。其中 `target` 是按组末确认时间关联的候选目标，不能当作画面中的实际计数。轨迹段号为空时保留空值。
3. 填写 `before_count,after_count`（画面可读的累计整数）、`before_landmark,after_landmark`（地形、视角、可见物）、`evidence_s`（精确到秒或帧号）、`verdict` 和 `notes`。看不清的值留空，说明缺什么。额外发现的转向或断点写入相邻行备注，保留时间码。
4. `verdict` 用「可见」「相悖」「待核」三选一。只判断当前线索能否从原片得到支持。未看原片就留「待核」并说明原因。不要把预填候选当成复核结论。
5. `rise` 只表示背景移动，可能来自弹网或镜头。`jump` 对应图标闪光，还要看角色是否离地。`glide` 要区分可用金圈和实际展开。同一种能力可以配不同衣服。视频无法确定本机按键时长、鼠标移动量或装备状态。

### 重建离线预览中的复核表

在项目根目录用下列命令核对本地 18 批与仓库内置结果。追加 `--out cache/pursuit-reviews-next.json` 可写入新文件，已有文件不会覆盖。没有本机交接目录也可直接运行离线预览。

```powershell
.venv\Scripts\python.exe tools/import_pursuit_reviews.py cache/gemini/7692a35
```

导入时先核对批次范围与原模板九列，再对照当前分 P、原片事件、独立轨迹和目标组。组名修订按原模板核对，不重新导入旧名称。只保留与事件绑定的结论和整数读数，不写入备注、本机路径、截图或操作。证据窗口可以重叠，起止读数各自顺序核对，布灵村后段插片单独比较。原始候选变化时先按受影响编号重新复核，再由 Codex 对照差异更新内置表。

### 已抽检的批次与修订

合并后的 `cache/gemini/7692a35/` 已覆盖 17 区、18 批、638 条候选。原始九列与模板一致，复核表标为可见 318 条、相悖 320 条。Codex 已抽检下表中的条目，尚未逐条独立确认全部动作。没有新证据时无需重新填表。P15 第一段仍缺两颗的原片证据。

| 分 P | 改过的事件 | 复核要求 |
| --- | --- | --- |
| P6 | 11、13、19 | 已补齐证据窗口起点。另核实 3、20 是织梦网弹升，不能据此追加空格 |
| P9 | 6、7、13、23、39、45、46、49 | 计数按事件当时的画面填写，后续达标时间放在备注。按 30 fps 零基帧号，f4052–f4351 为插片，f4352 回到 26/40。插片的 40/40 不计入主线 |
| P12 | 27、28、30 | 踢击和站在浮云上的画面也有按钮闪光。未证实由字幕遮挡引起，不按猜测修改检测器 |
| P16 | 20 | 108.9 秒已是 37/40，109.0 秒达到 38/40。35/40 出现在候选窗口之前 |

这 15 行修订保留了原始九列。新的复核记录也要把画面事实、后续进度和误报原因分开写。原片相同但检测器升级后，应核对时间区间再引用事件编号。

## 需要时再生成

已有工作表就跳过本节。换机器后若缺报告，先确认 17 份 852×480 原片可读。全量重建使用下方命令。只做落石谷时末尾加 `--area 落石谷`，同时需要 P16 的跳跃图标参考片。没有原片时先核对仓库数据并列缺口，不补造结果。

```powershell
$reports = "$work/inference-$(Get-Date -Format yyyyMMdd-HHmmss)"
& $py tools/infer_pursuit.py --source $videos --out $reports
```

以下命令从已生成的报告预填表格，首次在本机已执行。仅创建缺少的模板和首批表。下一批修改 `$batch`、模板名和编号范围。更换数据基线时同步更换 `$work`，不要覆盖旧批次。

```powershell
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path "$work/templates", $batch | Out-Null
$index = Get-Content -Raw -Encoding UTF8 "$reports/index.json" | ConvertFrom-Json
foreach ($item in $index.PSObject.Properties) {
    $r = Get-Content -Raw -Encoding UTF8 (Join-Path $reports $item.Value.file) | ConvertFrom-Json
    if ($r.area -ne $item.Name -or $r.source -notmatch '^BV1mBDYBAELq_p(\d+)\.mp4$') { throw $item.Name }
    $file = "$work/templates/p{0:D2}.csv" -f [int]$Matches[1]
    if (Test-Path $file) { continue }
    $rows = foreach ($e in $r.events) {
        [pscustomobject]@{
            source=$r.source; area=$r.area; id=$e.id; kind=$e.kind; start=$e.start; end=$e.end
            segment=$e.segment; target=$e.target; scene=$e.scene
            before_count=''; after_count=''; before_landmark=''; after_landmark=''
            evidence_s=''; verdict=''; notes=''
        }
    }
    $rows | Export-Csv -Path $file -Encoding UTF8 -NoClobber
}
if (-not (Test-Path "$batch/review.csv")) {
    Import-Csv "$work/templates/p06.csv" -Encoding UTF8 |
        Where-Object { [int]$_.id -in (1..8) } |
        Export-Csv "$batch/review.csv" -Encoding UTF8 -NoClobber
}
```

## 验收与交回

**每批**核对 id 无缺漏或重复，源字段和模板一致，每个结论有时间码或缺失原因。全量基线为 17 区、245 组、137 段轨迹、638 条候选（490 条上升、136 条跳跃图标、12 条飞花），其中 45 条无完整轨迹段号。仅 P15 的原片终值为 38，其余为 40。发现差异先记录版本与原始行。

**首批**复用修正后的 `valley-nine.json`。需要复现异常或验收新版本时，在新文件中重跑。检查读数 0 至 9 顺序齐全、十步验收、七个假设输入、两次转向未标定，抵达高台的动作应为 `wait`。纯表格复核不用每批重复跑全套。

```powershell
& $py tools/replay_valley.py "$videos/BV1mBDYBAELq_p6.mp4" --report "$batch/replay-$(Get-Date -Format yyyyMMdd-HHmmss).json"
& $py -m unittest tests.test_replay_valley tests.test_pursuit_trial
```

**接到整批回归任务时**运行 `& $py -m unittest discover -s tests`，记录通过、失败、跳过及原因。模拟、同源回放、独立录像、实机静帧、真实输入、实机完成分开写。参考[分段标定](pursuit_sections.md)和[本地试跑](visual_flow.md)。

在批次目录保存 `review.csv` 和下列格式的 `summary.md`。回复相对路径和待决项即可。Codex 抽检所有相悖项、空轨迹段、转向和能力切换，决定是否进入下一轮标定。

```text
批次 / Git 版本 / 原片文件 / 事件编号
已核对 __ 条，其中可见 __，相悖 __。另有待核 __，未开始 __
证据来源与限制
关键差异（事件 id、秒数、画面事实、缺少的证据）
运行命令与结果（含失败、跳过、未执行）
交付路径 / 需要 Codex 判断的事项 / 下一个未完成 id
```
