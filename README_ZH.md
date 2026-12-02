# Faster Mac Use (`fmu`) + `browser-routing` 技能包

[English README](README.md)

> **Windows 移植预览版：** 当前贡献分支新增 Windows 原生后端、可选 Live View 和托盘控制。请按下方说明从本地仓库安装；上游快速安装中的 PyPI 命令不会安装本分支。12 月 2 日的 Windows 修复版本通过独立云端验收 156 项；已安装的 Antigravity MCP 也通过真实 Chrome 验证，鼠标移动和焦点变化均为 0。此前 macOS 验收通过 74 项。具体版本、证据与待真机验证项见[验证记录](docs/windows-validation.md)。

## Windows 安装与使用（PowerShell）

需要交互式 Windows 桌面、Python 3.11 和 [uv](https://docs.astral.sh/uv/)。在本仓库的 `codex/windows-antigravity-hardening` 分支目录执行：

```powershell
uv venv --python 3.11
uv pip install -e .
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\fmu.exe --version
'{"code":"let tab = await cua.createBrowserTab(\"headless\", \"https://example.com\"); return await tab.snapshot();"}' | .\.venv\Scripts\fmu.exe
```

安装器会自动安装 Windows 专用的 `comtypes`、Pillow 和 WinRT OCR 依赖，无需 Swift 或 MSVC。打开记事本后可用下面的命令读取原生控件树：

```powershell
'{"surface":"app","app":"notepad"}' | .\.venv\Scripts\fmu.exe
```

Antigravity 用户执行 `.\.venv\Scripts\fmu.exe setup --antigravity` 即可。Windows 安装器自动将当前环境的 FMU **绝对路径**写入插件 MCP 配置，无需激活虚拟环境或手工改路径。也可使用 `python -m fmu`。PowerShell 传 JSON 推荐使用 stdin 管道形式。

原生验收测试会在准备阶段设置前台窗口和光标，必须在无人使用的独立测试桌面运行，并显式设置 `FMU_INTERACTIVE_TEST_DESKTOP=1`。日常使用的桌面不要运行整套原生验收；该标志不影响 FMU 正常后台操作。

使用已登录的 Chrome / Edge 时，在 `chrome://extensions` / `edge://extensions` 开启开发者模式，加载本仓库的 `extension/` 目录。运行下面命令启动桥接并确认 `connected=true`：

```powershell
'{"code":"return await cua.getBridgeStatus();"}' | .\.venv\Scripts\fmu.exe
```

该通道使用 `mode="extension"` 或 `cua.createBrowserTab("extension", url)`。上传本地文件时，需要在扩展设置中允许访问文件网址；无头模式不需要扩展。

Windows 原生控制优先使用 UIA Pattern 和明确支持的后台 Win32 消息；不支持的控件返回 `UnsupportedBackgroundControlError`。截图要求窗口未最小化，受保护内容及部分 GPU 应用可能不支持 `PrintWindow`。高权限窗口受 UIPI 隔离；OCR 需要 Windows OCR 语言包；Windows Live View 已有独立原生实现；Apple Continuity / iPhone Mirroring 仍为 macOS 专属。多显示器、高 DPI、提权窗口等仍需人工真机验证，见[设计文档](docs/windows-port-design.md)与[验证记录](docs/windows-validation.md)。

### Windows Live View 小窗口

默认关闭。需要观察后台操作时，在 Antigravity 调用 `cua.liveView(true)` 或传入 `{"liveView": true}`；关闭时用 `cua.liveView(false)` / `{"liveView": false}`。PowerShell 等价命令：

```powershell
.\.venv\Scripts\fmu.exe --live-view on
.\.venv\Scripts\fmu.exe --live-view off
```

小窗口显示浏览器或原生应用的后台画面、当前目标、会话和虚拟操作位置；支持 Stop / Resume、Zoom、Menu、Hide、Quit。拖动标题区可调整位置。窗口采用 `WS_EX_NOACTIVATE`，显示、刷新和控制按钮不会把键盘焦点从正在使用的应用抢走。托盘左键切换预览，右键打开控制面板。Hide 只隐藏预览；Quit 退出预览并关闭 FMU 守护进程。

`liveView` 表示已保存的开关设置；`visible` 表示预览进程最近一次上报的实际可见状态。显示或隐藏后，`visible` 可能在下一次约 200ms 的刷新中才更新；需要确认时再次查询 `statusBar`。`cua.liveView(false)` 隐藏窗口但保留托盘进程，彻底退出使用 Quit。

首次启动失败时，错误会附上启动日志路径和 stderr 摘要。Windows 默认日志位于 `%LOCALAPPDATA%\fmu\daemon-boot\`；使用自定义运行时路径时，日志位于该路径旁的 `daemon-boot/`。完整 traceback 保留在日志中，便于排查端口、文件共享或初始化错误。

菜单提供重置状态、会话列表、关闭指定会话的 Agent 标签、关闭全部 Agent 标签、恢复位置及原生目标高亮。关闭 Agent 标签仍受既有用户标签保护规则限制。用 `{"dumpUiSnapshots":"C:/path/to/output"}` 导出状态、源预览和可见的小窗截图。

实时原生预览要求目标窗口没有最小化；每约 500ms 后台捕获一次。浏览器预览复用现有截图/帧通道。受保护、最小化或不支持后台捕获的内容会显示错误，不会将目标置前或恢复窗口。多屏和其他 DPI 组合仍需对应硬件验证。

Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)

[![PyPI](https://img.shields.io/pypi/v/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![Downloads](https://img.shields.io/pypi/dm/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![GitHub stars](https://img.shields.io/github/stars/lifan-builds/faster-mac-use?style=flat)](https://github.com/lifan-builds/faster-mac-use/stargazers) [![Glama Score](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use/badges/score.svg)](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use)

`faster-mac-use` (`fmu`) 是一个面向 macOS 的后台多光标浏览器与原生应用控制引擎，现已直接捆绑 **[`browser-routing` 路由技能](.agents/skills/browser-routing/SKILL.md)** 和 **Antigravity 一键原生插件**。Agent 在 Chrome 后台 `"Agent"` 标签组和原生 Mac 软件里并行操作时，你的物理鼠标纹丝不动（`0.0 px` 偏移）、当前窗口不丢焦点、Chrome 144 无远程调试弹窗，每步返回几百 token 的 `+/~/-` `@uid` 增量 diff，而不是整张截图或几十万 token 的完整 DOM 树。

> **强烈推荐给 Antigravity 用户：** Antigravity 内置的电脑/浏览器子代理跑在独立的沙盒 webview 里，既偏慢又没法复用你平时已登录的 Chrome 标签页。用这一套 `faster-mac-use` + `browser-routing` 打包插件，一条命令就能把 MCP 引擎、五通道路由技能和常驻路由规则一起装进 Antigravity，让它默认走高速后台通道，彻底告别笨重的内置浏览器子代理。

![Faster Mac Use + Browser Routing 5-Lane Agent Harness](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/browser-routing-bundle.png)

## 一行安装（也可以直接把本仓库链接丢给你的 AI 客户端帮你装）

### 1. Antigravity 用户（推荐：一键原生插件）

自动把 `faster-mac-use` MCP + `browser-routing` 技能 + 常驻路由规则装到 `~/.gemini/config/plugins/faster-mac-use/`（不改 `config.json`，下一轮对话自动生效）：

```bash
uvx --from faster-mac-use fmu setup --antigravity
```

### 2. Claude Code / Codex / Cursor 用户

```bash
# 安装 browser-routing 技能到 ~/.agents/skills 以及已检测到的客户端目录
uvx --from faster-mac-use fmu setup --all

# 注册 MCP 服务
claude mcp add faster-mac-use -- uvx --from faster-mac-use fmu mcp
codex mcp add faster-mac-use -- uvx --from faster-mac-use fmu mcp
```

### 3. 五秒体验（不抢焦点、零安装）

直接在后台用 macOS 计算器算 `7 × 6 =`：

```bash
uvx --from faster-mac-use fmu '{
  "surface": "app",
  "app": "Calculator",
  "steps": [
    {"op": "key", "name": "escape"},
    {"op": "click", "name": "7"},
    {"op": "click", "name": "Multiply"},
    {"op": "click", "name": "6"},
    {"op": "click", "name": "Equals"}
  ]
}'
```

## 为什么要把 `faster-mac-use` 和 `browser-routing` 打包在一起？

光装一个快引擎往往不够：没有路由技能约束时，Agent 还是会习惯性去调内置的慢速浏览器子代理，或者看个 YouTube 字幕也要开网页、每点一下塞一个 `wait(3000)`、每步重读整棵 DOM 树、跑完留一屏幕孤儿标签页。

把 **`faster-mac-use`（执行引擎）** 和 **[`browser-routing`](.agents/skills/browser-routing/SKILL.md)（调度大脑）** 绑在一起后，每类真实交互都能直接走最快通道：

| 任务类型 | `browser-routing` 路由去向 | 实测速度 / 开销 |
| --- | --- | --- |
| **结构化数据 / Git / 接口** | 优先 CLI / API / 本地 MCP（`gh`、`curl` 等） | `0` 浏览器 token |
| **YouTube / B站 视频内容** | `youtube_transcript_api` + oEmbed / `yt-dlp --skip-download` | 约 `1.5s`，不开网页 |
| **公开信息检索** | 先用内置 `search_web`，只打开选中的目标页 | 不在搜索结果页瞎点 |
| **公开页 / 本地前端调试 QA** | `fmu` headless + `setViewport()` + `layoutAudit()` + `errors()` | **`49 ms` p50**（实测） |
| **已登录 Chrome / 扩展管理** | `fmu` MV3 扩展桥接（`ws://127.0.0.1:19222/ext`）后台标签组 | **`145 ms` p50**（实测） |
| **原生 Mac 应用与 `<canvas>`** | Swift `AXObserver` 守护进程 + Apple Silicon `Vision` 本地 OCR | **`103 ms` p50**，`0` 视觉 token |

### 7 天真实生产遥测（`fmu --perf 7`）

来自日常 Antigravity 高强度使用的 **8,460 次真实调用**（非玩具 benchmark）：
- **平均单次消耗 `576.1` tokens**（`p95 = 1,848`），**`67.0%` 命中紧凑 diff / unchanged**（`3,728` 次未变化 + `1,904` 次增量 diff）。
- **分通道中位延迟：** headless **`48.8 ms`**（`1,182` 次） · 原生 macOS AX **`103.5 ms`**（`845` 次） · 已登录 Chrome MV3 **`144.5 ms`**（`6,387` 次）。
- **单回合批量执行：** `7,697` 次有状态 REPL 链式调用 + `457` 次多光标并行调用 + `501` 次严格 CSP 缓存直通。

## 局限说明

- 原生 Swift `AXObserver` 和 Apple Silicon `Vision.framework` OCR 仅支持 macOS（需要给终端开辅助功能权限）。
- 操控已登录 Chrome 后台标签页需要加载仓库内附带的本地未打包 MV3 扩展（`extension/`）；无头模式 `headless` 无需扩展即可直接跑。

## 社区与开源协议

感谢 [LINUX DO](https://linux.do) 社区的开源氛围与技术交流支持。

本项目基于 [AGPL-3.0-only](LICENSE) 开源，并附带 [ATTRIBUTION.md](ATTRIBUTION.md) 中的 Section 7 署名条款；向本仓库提交 PR 需一次性签署 [CLA](CLA.md)。觉得顺手的话，欢迎点个 Star 支持一下。
