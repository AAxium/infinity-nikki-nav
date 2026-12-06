# P0-01 依赖与 OK-script 耦合深度审计报告（DEPENDENCY_REPORT）

> 任务编号：`P0-01`  
> 数据来源：`requirements.txt`、`requirements-lock.txt`、`.venv-runtime` `importlib.metadata` 实测元数据、全仓库 Python AST 扫描与静态正则检索。

---

## 1. Python 依赖清单

### 1.1 声明文件盘点
- `pyproject.toml`：**不存在**
- `setup.py`：**不存在**
- `requirements.txt`（仅 3 项直接声明）：
  1. `ok-script[default,qt,ocr]==3.0.5`
  2. `opencv-python==5.0.0.93`
  3. `onnxruntime==1.32.0`
- `requirements-lock.txt`：共锁定 **57 个包**（主要为 `ok-script` 传递拉入的 Qt/PySide6、MCP、OCR、键鼠与 HTTP 依赖）。

### 1.2 实际源码 AST `import` 全量第三方库清单

经对仓库全部 89 个 `.py` 文件执行 AST `Import / ImportFrom` 静态扫描，实际被项目源码导入的第三方库共 **11 组**：

| 第三方模块（AST 实测） | 对应包与锁定版本 | 命中文件数 | 实测许可证 | 风险与重构处置 |
|---|---|---:|---|---|
| `cv2` | `opencv-python==5.0.0.93` | 55 | Apache-2.0 | 低风险，**核心保留**（视觉定位/掩膜/仿射补偿） |
| `ok` | `ok-script==3.0.5` | 33 | **自定义协议 (`ok-script License`)** | **高风险（核心剥离目标）**：非标准 OSI 协议，含非守护线程挂起与重型 Qt/TaskExecutor 耦合 |
| `win32gui` / `win32con` / `win32process` | `pywin32==311` | 21 / 18 / 18 | PSF | 低风险，**核心保留**（独立 Win32 窗口/截图层基石） |
| `numpy` | `numpy==2.5.5` | 19 | BSD-3-Clause | 低风险，**核心保留** |
| `psutil` | `psutil==7.2.2` | 7 | BSD-3-Clause | 低风险，**保留**（进程检测与任务管理） |
| `starlette` | `starlette==1.10.0` | 4 | BSD-3-Clause | 低风险，**保留**（控制台 Web 服务） |
| `PIL` | `pillow==13.0.0` | 3 | MIT-CMU | 低风险，**保留**（图标/标注辅助） |
| `uvicorn` | `uvicorn==0.54.0` | 2 | BSD-3-Clause | 低风险，**保留**（控制台 ASGI 服务） |
| `onnxocr` | `onnxocr-ppocrv6==0.0.1` | 2 | 随模型/库发布（本地 ONNX） | **中风险（重型模型依赖）**：含 PP-OCRv6 检测/识别 ONNX 模型，仅在 `route_trial.py` / `route_batch_verify.py` 回退加载；新架构应降级为可选插件 |
| `onnxruntime` | `onnxruntime==1.32.0` | 1 | MIT | 低风险，随轻量本地推理可选保留 |
| `webview` | `pywebview==6.2.1` | 1 | BSD-3-Clause | 低风险，**保留**（桌面壳） |

### 1.3 传递依赖中的高风险/冗余项（来自 `requirements-lock.txt`）
- **重型 GUI 框架**：`ok-pyside-minimal==6.12.0.post2`、`shiboken6==6.12.0`（仅由 `ok-script` Qt GUI 拉入，剥离 `ok-script` 后可完全移除）。
- **协议敏感输入库**：`pynput==1.8.2`（**LGPLv3**）、`ok-d3dshot==0.1.5`、`PyDirectInput==1.0.4`、`mouse==0.7.1`（新架构建议统一替换为原生 Python `ctypes` `SendInput` 扫描码，零外部依赖且无 LGPL 顾虑）。
- **大型模型 / 付费 API 检查**：
  - 静态正则扫描 `openai|anthropic|gemini|api_key|https?://api\.|dashscope|deepseek`：**命中 0 次**，确认项目**无任何付费 API 调用**，也未引入 `torch` / `ultralytics` / LLM SDK 等重型模型依赖。

---

## 2. OK-script 耦合点全量明细表（静态检索验证）

检索口径：`from ok` / `import ok` / `ok-script` / `ok_infinity_nikki` / `BaseTask` / `TriggerTask` / `TaskExecutor` / `DeviceManager` / `PynputInteraction` / `TaskTestCase`  
统计结果：**总计命中 84 行，覆盖 44 个文件**（其中 **33 个文件直接 `import ok`**，其余 11 个为弱耦合/注释/配置引用）。

### 2.1 核心业务与工具层耦合明细（按文件 + 行号）

| 文件路径 | 命中行号 | 耦合方式 | 耦合等级 | 重构处置 |
|---|---|---|---|---|
| `launcher.py` | L28 | `from ok import OK` | **强耦合** | 替换为独立 `nikki_nav` 启动入口 |
| `tasks/daily.py` | L10, L11, L16 | `from ok import BaseTask`、`PynputInteraction`、`class DailyTask(BaseTask)` | **强耦合** | 剥离基类，重写为独立任务实现 |
| `tasks/story.py` | L4, L5, L16 | `from ok import TriggerTask`、`StoryTrigger(TriggerTask)` | **强耦合** | 剥离 `TriggerTask`，迁入独立状态机 |
| `tasks/route_runner.py` | L29（间接） | `from tasks.daily import DailyTask`（令无 `ok` 环境无法 import 本文件） | **强耦合（导入链）** | 拆分纯执行引擎与旧 `RouteRunner(DailyTask)` 壳 |
| `tasks/stardust.py`, `stardust_route.py`, `starlight.py`, `calibrate.py`, `bubble_table.py`, `claim_today.py`, `exchange_visible.py`, `inspect_wishes.py` | 顶层（间接） | 继承 `DailyTask(BaseTask)` | **强耦合（导入链）** | 抽离纯视觉/解析函数，移除 `DailyTask` 继承 |
| `tasks/daily_ui.py` | L71–72, L265–267 | `DeviceUI` 鸭子类型包装 `DeviceManager` | **弱耦合** | 改为适配独立 `nikki_nav/input/` 接口 |
| `tasks/navigator.py` | L37–47 | 尝试导入 `stardust_route.player_arrow`，缺失时保留回退常量 | **弱耦合** | 迁入 `nikki_nav/movement/` 与 `vision/` |
| `tools/capture_dataset.py` | L82–83, L95 | `from ok import OK`（`build_runtime()` 借用截屏与 `DeviceManager`） | **强耦合** | 替换为独立 Win32 `capture.py` |
| `tools/shadow_observe.py`, `controlled_single_trial.py`, `route_trial.py`, `route_batch_verify.py` | 实机分支内 | 仅 `--mode live` 延迟导入 `capture_dataset.build_runtime()` 与 `DeviceUI` | **弱耦合** | 切换为独立 `nikki_nav/input/` 即可彻底去 OK |
| `console/control.py` | L1, L5, L7, L25 | 通过 `work/run_ok_task.py` 启动 `config.py` 注册任务 | **弱耦合** | 切换为调用独立 `nikki_nav/task/runner.py` |
| `console/data.py` | L4, L11, L148, L331 | 只读解析 `logs/mcp/` 与 `configs/Task.json` | **弱耦合（只读兼容）** | 保留兼容并扩展读取 `data/nav.db` |
| `config.py` | L7 | ok-script 配置字典 | **弱耦合** | 逐步替换为 `data/` 配置体系 |
| `tests/test_recognition.py` | L6 | `from ok.test.TaskTestCase import TaskTestCase` | **强耦合** | 改为独立 OpenCV/OCR 夹具单测 |

### 2.2 `work/` 诊断与工具目录耦合明细（26 个文件直接 `import ok`）
- **直接强耦合（26 个文件）**：`work/run_ok_task.py`（L134）、`work/calibrate_live.py`（L17）、`work/doctor_daily.py`（L45, L168）、`work/grab.py`（L15）、`work/observe_screen.py`（L14 `BaseTask`）、`work/probe_capture.py`（L15）、`work/probe_dm.py`（L12）、`work/verify_capture.py`（L15）、`work/verify_daily.py`（L55）、`work/verify_daily2.py`（L116）、`work/verify_daily3.py`（L136）、`work/verify_flow.py`（L95）、`work/verify_keys_live.py`（L88）、`work/verify_ui.py`（L73），以及 12 个 `work/diag_*.py`（`diag_admin.py`、`diag_admin2.py`、`diag_classify_fixtures.py`、`diag_clean.py`、`diag_click.py`、`diag_exit.py`、`diag_focus.py`、`diag_keymap.py`、`diag_keys.py`、`diag_menu.py`、`diag_menu2.py`、`diag_mouse.py`、`diag_probe.py`、`diag_sysclick.py`）。
- **完全独立可复用（6 个文件）**：`work/elevated_worker.py`、`work/run_job.py`、`work/run_elevated.py`、`work/setup_task.py`、`work/pack.py`、`work/audit_routes.py`。

---

## 3. 静态检索验证摘要

```text
1) 远程仓库与提交核查：
   git remote -v           -> origin https://github.com/AAxium/infinity-nikki.git
   git ls-remote origin HEAD -> e62ef985eb3e76be967dd8909dd3e812712b8d82 HEAD
   git ls-files            -> 共 155 个追踪文件

2) AST 第三方库与付费 API 扫描（89 个 .py 文件）：
   实际导入第三方库：cv2(55), ok(33), win32gui(21), numpy(19), win32con(18), win32process(18),
                     psutil(7), starlette(4), PIL(3), uvicorn(2), onnxocr(2), onnxruntime(1), webview(1)
   付费/外部 LLM API 命中：0 处
   ok_infinity_nikki 引用命中：0 处

3) OK-script 耦合静态扫描：
   总命中 84 行 / 44 个文件（33 个文件直接 import ok，11 个文件为弱耦合/注释/配置）
```
