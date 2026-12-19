# 星光的追寻开发计划

## 实机验证前的离线检查

以下命令在开发 worktree 根目录、Python 3.12 虚拟环境中运行。输出目录须未创建。各命令只使用文件和回放，不创建实机设备。

```powershell
python tools/check_pursuit.py --plan cache/calibration-review
python tools/check_pursuit.py --simulate cache/count-check
python tools/check_pursuit.py --profile cache/count-check/纪念山地/profile.json
python start_flow.py cache/count-check/纪念山地/profile.json --replay cache/count-check/纪念山地/frames
```

- `--plan` 导出 17 区标定清单，含能力、解锁节点、地标、计数和攻略时间。可用 `--area 纪念山地` 限定某区。清单中的名称为建议标记名，仍要实测轮盘槽位、移动、转向、落点和返回路径。乐佳朵街区的 40/40 仅为验收目标，时间和位置留空。
- `--simulate` 使用合成图片验证每组从 0 到 40 的顺序和中间漏拾停止。合成移动仅用于测试执行器，不能用于游戏，亦不证明原片收齐。回放记录在 results.json。所有模拟配置均带 simulation 标记。
- `--profile` 加载本地 PNG 和标定 JSON，编译指定路线并检查动作、计数、能力、节点及完成回执配置。输出 checkpoints 为空表示没有开启逐组核验。静态检查无法证明模板在真实画面上有效。
- 既有的只读录制会保存 timestamps.json。离线选区与定位工具的 `--video` 也可传入该 PNG 目录。丢帧时重置连续匹配。旧目录没有时间戳时按 20 帧/秒估算。游戏窗口不在前台或被遮挡时不要收集标定资料。

### 逐组核验规则

旧配置可以继续仅检查终点。开启逐组核验时，在直线路线 steps 的每组最后一步设置整数 checkpoint，或在图路线 graphs 的必经节点设置 checkpoint 并指定独立 start 节点。图路线不接受边内动作的 checkpoint。标记名为 count/0、count/4 等，每个数字使用相同的截图框，确保有足够纹理且可区分。不允许跳组或省略最后的 40。无论是否启用计数，终点都需要独立的 pickup 和 finish 证据。

例如纪念山地的组末目标为 4、8、11、14、18、21、25、29、32、35、40。确认起点区域后先核对 0。每组动作结束释放按键，连续两帧命中对应读数才允许推进。图路线按计数次序规划，禁止提前走过后续目标。计数超时即停止，不能当作移动卡住而绕过。每个节点应选能同时观察地标与计数、且不会立即被结算面板遮住的位置。

## 录像复核与分区识别

在项目根目录激活 Python 3.12 虚拟环境。参考片放在 cache/pursuit/BV1mBDYBAELq_p1.mp4 至 BV1mBDYBAELq_p17.mp4，按原合集分 P 命名。每次使用新的报告名。首次分析需建立 17 区索引，后续使用本地缓存。变更地图裁剪或特征算法后使用 --rebuild。

```powershell
python tools/audit_pursuit_maps.py --video cache/pursuit/mountain-independent.mp4 --report cache/auto.json
python tools/audit_pursuit_maps.py --split --report cache/split.json
python tools/audit_pursuit_maps.py --report cache/cross.json
```

第一条识别单条录像，复用各区匹配结果输出逐帧报告。至少需要 10 个有效匹配样本，且第一名至少为第二名的两倍，否则返回空分区和空时间轴。第二条用同一参考片错帧自检，按 10 Hz 特征序列的偶数项建立索引，每四项取第二项查询。第三条将每条攻略与其他 16 区对照，并评估已存在的独立录像。以上均为离线分析。

### 核对计数和回走

```powershell
python tools/locate_pursuit.py --minimap --counter --area 纪念山地 --video cache/pursuit/mountain-independent.mp4 --report cache/pursuit/area-1-2.json
python tools/locate_pursuit.py --minimap --counter --area 花焰群岛遗迹区 --video cache/pursuit/BV1EA4kzvE3A_p2.mp4 --report cache/pursuit/area-2-2.json
python tools/locate_pursuit.py --minimap --counter --area 花田民居 --video cache/pursuit/BV1EA4kzvE3A_p3.mp4 --report cache/pursuit/area-3-2.json
python tools/build_pursuit_review.py
```

本机已生成 [三条录像复核页](../cache/pursuit/review.html)。也可在 [空白复核页](../routes/pursuit_review.html) 先选单条报告，再选同一条 MP4。点击时间轴定位，点击计数提前两秒播放。回走由参考片时间变化推断，当前帧会撤去目标。丢失、冲突、跨段时重置方向判断。定位每秒两次，计数每秒五次。计数只支持上述三个分区，要求从零开始且顺序命中每个组末计数。报告的 matched 包含疑似回走时已定位但暂停目标的样本。

### 当前验证基线

| 独立录像 | 定位样本 | 计数冲突 | 疑似回走样本 | 组末计数 |
| --- | ---: | ---: | ---: | ---: |
| 纪念山地 | 321 / 733 | 9 | 5 | 11 / 11 |
| 花焰群岛遗迹区 | 263 / 925 | 0 | 1 | 12 / 12 |
| 花田民居 | 165 / 578 | 0 | 0 | 14 / 14 |

三条独立录像来自 [爱玩游戏的喵又](https://www.bilibili.com/video/BV1EA4kzvE3A/)，手册已按累计数提供 37 个对照链接。17 区同片错帧识别全部选对，272 组跨区对照的 86176 次查询没有输出错误目标。这批录像也用于调整阈值，结果不能直接外推到未见过的版本、视角或实机。仍需第三方录像和国服实机标定。

## 1. 从计数分组细化到视频帧

保留 17 区原始分组，在每组内部补充有画面支持的中间计数。先核对时间、分区、序号，再开放手册逐帧查看。计数只能说明截至该帧的累计进度，不能证明单枚坐标。乐佳朵街区缺少 39、40 的证据，优先找同版完整录像。布灵村的提前演示不重复计数。

## 2. 补齐断点与路线分段

以纪念山地为第一条试验路线，先完成石桥、草堆、织梦网、圆池之间的地标对齐。用同一地区的独立底图和连续国服画面核对位置、朝向与高度层。补录断点前后的地标，未对齐时保持分段，不跨段插值。逐区记录能对齐的点、未识别的点和回退锚点。

## 3. 只读回放与跟跑验证

用独立录像测试当前位置、下一地标、预期计数与漏拾提示。覆盖跌落、跳剪、重复片段和错误分区。验收要求是未知画面停止推进，重复经过同一位置不重复计数，结算读数与路线记录一致。先通过纪念山地，再扩展到飞花滑翔、黏黏爪和多层云台等路线。

### 早期基线 · 纪念山地只读定位试验

在项目根目录使用 Python 3.12 虚拟环境。默认参考文件为 cache/pursuit/BV1mBDYBAELq_p1.mp4。报告路径需尚不存在。

```powershell
python tools/locate_pursuit.py --report cache/mountain-check.json
python tools/locate_pursuit.py --video cache/pursuit/BV1mBDYBAELq_p2.mp4 --report cache/negative-check.json
```

用 --video 指定另一条同区录像，或用 --reference 指定与分区时间轴完全对应的原片。省略 --video 时在 30 fps 攻略片上每秒建立 10 个索引，查询每秒 2 帧，错开一帧。按画面结构与时间连续性匹配，不读游戏内存，不发按键。

- matched 给出参考秒数、独立轨迹段号、附近场景和该组目标累计值 expected。目标不是实测进度。
- lost 表示画面未知、匹配歧义、时间跳变或尚待第二帧确认。gap 表示已找到参考画面但轨迹中断。两者都不给出目标。
- 首次验证在 266 帧中匹配 214 帧，4 段分别为 175、7、12、20 帧。已匹配帧中没有超过 1 秒的偏差。113.1、120.1、131.5 秒落在断点，另 49 帧未定位。栖愿遗迹对照 335 帧均未匹配。以上只反映这两条片源。不同视角、独立同区录像以及真实跌落恢复尚待验证。

### 早期基线 · 独立录像的计数核对

使用 [爱玩游戏的喵又的纪念山地攻略](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1) 作独立验证。将对应 480p 录像放到下方路径，用原分区合集 P1 作参考。

```powershell
python tools/locate_pursuit.py --counter --video cache/pursuit/mountain-independent.mp4 --report cache/independent-check.json
```

计数回看（首次连续两次匹配，链接向下取整到秒）

[0/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=13) · [4/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=26) · [8/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=57) · [11/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=102) · [14/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=128) · [18/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=170) · [21/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=190) · [25/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=229) · [29/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=260) · [32/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=283) · [35/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=327) · [40/40](https://www.bilibili.com/video/BV1EA4kzvE3A/?p=1&t=345)

独立录像 733 个样本没有可靠场景匹配。计数从 0 到 40 依序确认 11 组，345.5 秒确认 40。栖愿遗迹对照 335 个样本只确认起始 0。last_checkpoint 是上次依序确认的组末计数，next_required 是尚未确认的下一组。截断、跳组或从中途开始可能一直无法推进。相同计数顺序不能证明分区、位置或任务结算。初版仅支持纪念山地完整录像。

### 早期基线 · 小地图跨录像匹配

```powershell
python tools/locate_pursuit.py --minimap --counter --video cache/pursuit/mountain-independent.mp4 --report cache/mountain-map.json
```

标准参考图以 852×480 为基准，中心 (73,64)，半径 48。查询时同时尝试中心 (110,127)、半径 110 的放大图。缩放后屏蔽角色箭头、边缘和上方字幕。地图须北向固定。连续匹配且候选时间足够明确时才显示参考片位置。若已确认计数与位置冲突，报告 conflict 并撤去目标。缺失计数可能导致后续冲突，不能据此断定漏拾。

在用于调整布局和阈值的独立攻略中，733 个样本有 436 个输出提示、12 个计数冲突、1 个轨迹断点、284 个未匹配。栖愿遗迹 335 帧与心愿洞窟 517 帧均未输出匹配。覆盖率不代表定位准确率。下一步用第三条录像核对路段和方向，重点检查转弯、停留、回走与长时间丢失后的恢复。

## 4. 接入执行器

独立标定追寻卡、能力轮盘、起点、落点、拾取回执和结算画面。每段验证成功才推进，失败停止或返回已核验的锚点。实机输入沿用前台检查、急停与释放按键机制。攻略时间和光流轨迹不直接转换为按键时长。
