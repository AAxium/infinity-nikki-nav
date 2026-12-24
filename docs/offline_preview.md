# 离线地图与回放

已有导出的 HTML 时，直接用桌面浏览器打开即可。底图、路线和样本都在这个文件里，页面无需网络、本地服务或游戏客户端。可在“模拟规划”中点“播放”，切换“绕开模拟障碍”，比较默认路线“无界枢纽 → 主岛”的拐点和长度。

## 从源码打开

在项目根目录创建独立的 Python 3.12 虚拟环境，安装根目录 `requirements.txt`。以下命令中的 `python` 指已激活环境的解释器，未激活时可用 Windows 的 `.\.venv\Scripts\python.exe` 或 Linux 的 `.venv/bin/python`。

```sh
python start_nav.py --check-maps --learned-json examples/offline_world.json
python start_gui.py --offline-preview
```

第一个命令返回 `ok=true` 后再继续。第二个命令在 `cache/` 生成页面并尝试在默认浏览器打开。未配置浏览器时，手动打开打印出的文件。Linux 没有 `DISPLAY` 时，直接运行 `python start_gui.py` 也会进入此预览。Tk 桌面里可从“设置”选择“地图与回放”。

只导出页面可运行 `python start_nav.py --offline-preview cache/navigation.html`。已有文件会被保留，再次导出请换一个新文件名。单文件预览固定使用仓库内置的星海样图及五个站点，校验自定义目录不会改变预览底图。

## 读懂地图检查结果

- `--check-maps` 检查 `maps/` 下除 `raw/` 外各区域子目录。可用 `--maps-root PATH` 指定另一套地图根目录。检查项包括 PNG 解码及像素摘要、清单尺寸、坐标变换、区域重名底图和可选的站点文件。JSON 使用无 BOM 的 UTF-8 编码，字段名不可重复。
- 内置的 `star_sea` 和 `wishfield` 是同一张 960 × 495 样图，各含五个站点。后者会标为 `placeholder=true` 并显示警告，仅用于模拟。校验通过只说明文件和坐标自洽，无法证明地形可通行或区域与现实一致。
- 在检查模式下，只有显式传入 `--learned-json` 才会检查资源点。支持 `learned_world_v1` 的 `resources` 列表，缺少区域字段的点使用 `--region` 指定的区域，默认 `wishfield`。示例文件有两个有效点。校验会检查编号、材料、区域、投影范围、数量和置信度。像素坐标满足 `0 ≤ x < 宽` 且 `0 ≤ y < 高`。
- 检查不打开数据库。退出码 0 表示无错误，2 表示检查失败或参数有误。先看 `errors` 和 `warnings`，再看 `resources.invalid` 和 `resources.issues`。后者最多列出 20 个错误，数组下标从 0 开始。检查是单独的步骤，模拟命令不会代为执行。

心愿洞窟的离线预览和跟跑手册都按原尺寸、缩放后两路回放的较晚确认帧更新计数。第 365 帧首次确认 0 颗，第 3961 帧确认 17 颗，第 7634 帧确认 40 颗。炮台飞行中，计数可能先于轨迹恢复，页面保持位置空白。

跟跑手册「小地图相对轨迹」列出全部 137 段。默认展开 73 段，另 64 段因采样点少或位移小而折叠。每段可跳到本段起点、末点和段内组末确认帧。没有测到位移的那段只画起点，不推算移动方向。

## 三种预览

1. **模拟规划**。导出时由项目的 A* 算法预计算 20 对有向起终点在有障碍和无障碍时的 40 条路线。斜纹矩形是人为加入的障碍，其他格子统一按可通行处理。动画时长只用于演示。
2. **模拟记录**。可播放内置的 28 条采样，也可以用下面的命令生成新记录，然后通过“导入 JSONL”打开结果中 `trace_file` 指向的文件。预计结果为 `dry_run=true`、`state=COMPLETED` 和模拟计数 2。每行一个 JSON 对象，字段见 [示例](../examples/offline_trace.jsonl)。只接受同一区域、`clock=simulation`、时间严格递增的 2 至 20,000 条采样，文件上限 4 MiB。错误文件不会替换已加载记录。刷新页面会恢复内置样本。
3. **分区回放**。选择分区、片段或场景读数，拖动时间轴或切换播放速度。数据源为 [追寻记录](../routes/pursuit.json) 中的 17 区、137 段相对轨迹和 245 个组末读数。每段原点独立，空档不连线，也不推算绝对位置。乐佳朵街区只记录到 38/40，最后两个未知。

分区回放的「时间线」可切换到[攻略录像动作线索](../routes/pursuit_cues.json)。编号对应同区动作报告。落石谷第 8.3 秒和 9.4 秒有画面上升，此时还没有可定位的轨迹。点击 20.1 秒的飞花线索会显示先前已记录的 6/40，到 24 秒才更新到 9/40。播放中极短的提示至少显示 0.25 秒。所有线索均供复核，页面不会发送操作或读取本机游戏。

```sh
python start_nav.py --dry-run --learned-json examples/offline_world.json --goal starlight_pursuit=2 --trace-movement
```

如有与分区匹配的本地 MP4，可另开[跟跑手册](../routes/starlight_pursuit.html)，按页面提示选择文件。点时间码会播放，点组末读数会暂停。换区、选择错误文件或退出本地回放都会释放旧视频。损坏或短到无法定位分区起点的文件会提示错误。手册另有外部攻略链接，离线核对无需访问它们。

## 针对性回归测试

```sh
python -m unittest -v tests.test_map_audit tests.test_offline_preview tests.test_p3_02_pathfinder tests.test_pursuit_replay tests.test_p1_manual_and_daily_ux.StarlightManualTests
```

手册的脚本测试需要 Node.js，未安装时会跳过。浏览器预览和地图校验本身不依赖 Node.js。
