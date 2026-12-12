# 无限暖暖 · 独立视觉导航

用小地图定位、规划采集路径，并从录像学习资源点。桌面和命令行共用 `core/`，无需 ok-script、Qt、MCP 或计划任务。实机仅支持 Windows 国服客户端，使用前台画面与键鼠输入，不读取游戏内存或修改游戏文件。

## 安装

使用 Python 3.12。在项目根目录打开 PowerShell，创建独立环境。桌面入口需要 Python 自带的 Tcl/Tk。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe start_gui.py
```

桌面默认选择**离线演练**。点击“开始”可用两个模拟点完成一次采集，结果仅保存在内存中。实机模式读取自己的数据库，默认不会加载演练样例。原来的 `start_console.py`、`start_console_app.py` 和 `start_desktop.py` 也会打开此窗口。

## 命令行

以下命令使用已激活环境中的 Python。Linux 可以运行离线演练、视频学习和回归测试。

```bash
python start_nav.py --dry-run --learned-json examples/offline_world.json --goal starlight_pursuit=2 --trace-movement
python -m unittest discover -s tests
```

演练应返回 `COMPLETED` 和 `collections_succeeded=2`。启用录制后，结果中的 `trace_file` 可交给 `python tools/analyze_live_trace.py <文件路径>`。实机轨迹使用单调时钟，演练使用模拟时间。若 `trace_truncated` 为真，文件已达到容量限制。

### 从录像建立自己的点位库

把跑图录像放入 `videos/`，用与录像匹配的地图区域学习。以下示例使用 `wishfield`。学习会写入 `data/nav.db` 和 `data/learned_world.json`，不会连接游戏或发送输入。

```bash
python start_nav.py --learn-only --video-dir videos --region wishfield --materials starlight_pursuit
```

首次实机使用前请检查学习报告是否有可用资源点。没有可达目标时任务会安全结束并报告 `NO_REACHABLE_TARGETS`。

### Windows 实机

登录后让游戏保持前台且无遮挡。先用下列命令检查定位，再开启只读领航，由你手动移动角色。

```powershell
python start_nav.py --probe-live
python start_nav.py --assist-mode --goal starlight_pursuit=2
```

桌面的“自动采集”模式会发送键鼠输入，按 **F12 或 End** 急停。仅在确认定位和目标正确后使用。默认扫描码后端不需要额外包。可选串口、虚拟手柄后端分别需要 pyserial、vgamepad 和相应设备或驱动。

## 迁移范围

独立入口覆盖导航、采集、轨迹分析、视频学习和数据集抓帧。旧版清日常、剧情、网页面板与 MCP 尚未迁移。仓库的 `legacy/` 只用于查阅旧代码，可以从独立安装中完全省略。旧版完整快照对应 `1761e5b`。
