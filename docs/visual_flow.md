# 星光追寻和心愿的画面标定

`start_flow.py` 使用前台画面中固定位置的图标、文字或地标作为操作条件。随包提供两段可重建的**合成回放**，未提供已校准的国服实机路线、能力键位或消费确认模板。已有手册的 17 区攻略仍供人工参考。

## 先跑离线样例

以下命令从项目根目录运行。生成目录需为空且尚未创建。样例带有 `simulation` 标志，实机模式拒绝执行。

```powershell
python examples/build_flows.py cache/demo
python start_flow.py cache/demo/route/profile.json --replay cache/demo/route/frames
python start_flow.py cache/demo/daily/profile.json --replay cache/demo/daily/frames
python start_flow.py cache/demo/daily/profile.json --scan cache/demo/daily/frames/000.png
```

也可在桌面“朝夕心愿”页点“读截图”，依次选 `cache/demo/daily/profile.json` 和 `cache/demo/daily/frames/000.png`。识别后会填表计算，不向游戏发送输入。示例从 100 分出发，扫荡和拍照后预计达到 500 分，87 体力中 40 用于一次扫荡，40 兑换 4 份闪亮泡泡，剩 7。

## 采集和标记

在 Windows 国服客户端中固定分辨率、界面缩放和视角。运行采集命令后有 5 秒切回游戏。保持窗口在前台且无遮挡。截图和录制只保存客户区归一化后的 960×540 PNG。画面可能包含账号信息，建议保留在本机忽略目录 `cache/` 下。

```powershell
python start_flow.py --record cache/run01 --seconds 10
python tools/mark_flow.py cache/route.json cache/run01/00000.png
python start_flow.py --capture cache/wishes.png
python tools/mark_flow.py cache/wishes.json cache/wishes.png --wishes cache/today.json
```

- 录制目标为每秒 20 帧，单次 1 至 30 秒。每次使用新目录。实际速度受机器和写盘速度影响。回放按文件名顺序读取 PNG，每帧按 50 毫秒估算。
- 标定工具支持拖框、退格撤销、回车保存、Esc 放弃。无需裁图。每个标记在 JSON 中记录为 `[参考图相对路径, x, y, 宽, 高]`。保留原图，框取至少 8×8 像素的独特区域，避开动态背景。重复运行可追加不同名称的标记。
- `cache/today.json` 是先在桌面按同一张截图手填并另存的六项心愿。按提示依次框出当前积分、现有体力和六条完整心愿。截图须同时看清八个字段。不同心愿、数字和状态需要新的样本，使用不同截图文件名追加。仅能识别已标定组合，无法推断新文字、估时或跨页信息。
- 实机截屏须用项目的前台采集接口。标定工具本身只加载本地文件。匹配在原位置检查颜色误差和图像相关度。未识别或出现冲突时停止，应检查模板、UI 缩放、进度与当前画面。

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
