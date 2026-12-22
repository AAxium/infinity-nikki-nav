# 星光的追寻 · 能力套装核对表

2026-12-12 整理。先在游戏追寻卡上确认地区，再在[跟跑手册](../routes/starlight_pursuit.html)选择地区。能力名和基础套装名来自 [BWIKI 套装图鉴](https://wiki.biligame.com/wxnn/套装图鉴)，路线证据来自彤梨咚咚的[分区合集](https://www.bilibili.com/video/BV1mBDYBAELq/)和[12 月 7 日攻略](https://www.bilibili.com/video/BV1YRkDzdEbM/)公开预览帧与字幕。下列五套在图鉴中均列为“无限之心”获取。先看自己有没有对应能力及节点，不要仅按视频服装外观判断。

| 能力与基础套装 | 路线中何时用 | 失误时先检查 |
|---|---|---|
| 漂浮 · [轻盈泡泡](https://wiki.biligame.com/wxnn/套装轻盈泡泡) | [心愿洞窟 1:58](https://www.bilibili.com/video/BV1mBDYBAELq/?p=3&t=118) 去船上；[蜗牛农场 1:43](https://www.bilibili.com/video/BV1mBDYBAELq/?p=11&t=103) 收空中结晶 | 看下方落点，确认高处结晶已拿到再落地。 |
| 飞花滑翔 · [飞花的追忆](https://wiki.biligame.com/wxnn/套装飞花的追忆) | 花田民居、[落石谷 0:57](https://www.bilibili.com/video/BV1mBDYBAELq/?p=6&t=57)、星空钓场、花焰群岛遗迹区、布灵村 | 看清风圈和风场。花焰群岛 [0:26](https://www.bilibili.com/video/BV1mBDYBAELq/?p=8&t=26) 借风场即可，[1:33](https://www.bilibili.com/video/BV1mBDYBAELq/?p=8&t=93) 才建议开飞花。 |
| 变小 · [迷你星芒](https://wiki.biligame.com/wxnn/套装迷你星芒) | [心愿洞窟 2:24](https://www.bilibili.com/video/BV1mBDYBAELq/?p=3&t=144) 切换后进入小洞 | 0:31 的提示指解除变小、恢复原身。返程穿洞和到达炮台后还要再次变小。 |
| 变大 · [森野茸裔](https://wiki.biligame.com/wxnn/套装森野茸裔) | 菇菇聚落开头；[迷雾森林 1:13](https://www.bilibili.com/video/BV1mBDYBAELq/?p=12&t=73) 拿高处结晶 | [1:58](https://www.bilibili.com/video/BV1mBDYBAELq/?p=12&t=118) 蹦床上保持变大，随后解除才会弹起。 |
| 黏黏爪 · [掠影飞梭](https://wiki.biligame.com/wxnn/套装掠影飞梭) | [菇菇聚落 1:13](https://www.bilibili.com/video/BV1mBDYBAELq/?p=10&t=73) 拖拽；[蜗牛农场 0:15](https://www.bilibili.com/video/BV1mBDYBAELq/?p=11&t=15) 连续抓取 | 拖拽还需核对无限之心节点，教程指向第二个节点。没有瞄准点时先靠近，下一点出现后再接技能。 |

## 12 月 7 日三条路线

- [蒂多尼村 0:25](https://www.bilibili.com/video/BV1YRkDzdEbM/?p=1&t=25) 的弹床可直接跳上去。字幕明确提醒此处直接用匿影会被挡住。
- [表达之冠 0:10](https://www.bilibili.com/video/BV1YRkDzdEbM/?p=2&t=10) 的滑索用场景互动。到 [1:48](https://www.bilibili.com/video/BV1YRkDzdEbM/?p=2&t=108) 离开屋顶时，教程另有漂浮提示。
- [万相境彩魇城 2:19](https://www.bilibili.com/video/BV1YRkDzdEbM/?p=3&t=139) 先上柱再上云，走到第二片云的尽头再下落。抽样字幕未确认额外套装要求。

## 对自动导航的影响

现有 `ControlCommand` 能表达移动、转向、跳跃和交互，但没有能力状态反馈。录像时间用于定位教学片段。若要自动执行，需先识别能力是否可用、角色是否处在正确形态、场景交互提示或瞄准点是否出现，然后在切换后核对结果。尤其要区分“已装备”和“正在变大”，否则重复触发可能把状态切反。[画面流程执行器](visual_flow.md)可以按标定的前后画面执行短按和状态检查。未采集到可靠画面前保留人工操作。

资料只覆盖抽样可见路段，不代表完整游戏机制、最低通关配置或实机验证。可补看[变大和黏黏爪教学](https://www.bilibili.com/video/BV1bZSjBHE7b/)及[黏黏爪能力解析](https://www.bilibili.com/video/BV1xWU9BjEaD/)。
