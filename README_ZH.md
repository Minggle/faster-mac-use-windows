# Faster Mac Use (`fmu`)

[English README](README.md)

> **Windows 移植预览版：** 当前贡献分支新增 Windows 原生后端、可选 Live View 和托盘控制。请按下方说明从本地仓库安装；上游快速安装中的 PyPI 命令不会安装本分支。12 月 2 日的 Windows 修复版本通过独立云端验收 160 项；已安装的 Antigravity MCP 也通过真实 Chrome 验证，鼠标移动和焦点变化均为 0。此前 macOS 验收通过 74 项。具体版本、证据与待真机验证项见[验证记录](docs/windows-validation.md)。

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

**FMU × Site2CLI × Agent Autofill** —— 16 个公开站点直接变成零标签页 CLI，安全复用已保存登录，并在你继续打字时后台驱动 Chrome 和原生 Mac。

```sh
npx skills add lifan-builds/faster-mac-use   # 一键安装 4 个 MIT Agent 技能（Claude Code / Cursor / Codex / OpenClaw）
uvx faster-mac-use mcp                       # 直接启动 stdio MCP（或：brew install lifan-builds/tap/fmu）
```

```sh
fmu site install --pack starter  # 16 个公开适配器，支持离线安装
fmu learn https://example.com/api/items.json
fmu bench hn-algolia front_page
```

> **直接复制发给 Claude Code / Cursor / Codex / 任意 Agent：**
> `安装 faster-mac-use（运行 npx skills add lifan-builds/faster-mac-use 和 uvx faster-mac-use mcp），用 fmu doctor 验证环境，后续后台操作 Chrome、零标签页站点 CLI 与原生 Mac 应用统一走 fmu。`

**[▶ 免安装在线体验：4 工具同屏竞速回放 & 186 站点 CLI 命令浏览器 → clifan.com/faster-mac-use](https://clifan.com/faster-mac-use/)**

[![1× 原速 Mac 实屏录制：左侧前台实时编码，右侧后台驱动已登录 Chrome 与原生 Mac 应用，鼠标偏移 0.0 px](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/fmu-background.webp)](https://clifan.com/faster-mac-use/)

**[⭐ 在 GitHub 上点 Star](https://github.com/lifan-builds/faster-mac-use)**：如果 `fmu` 帮你省掉了一次抢焦点，点个 Star 能让更多 Agent 开发者发现它。

> 协议说明：仅在本机把 `fmu` 当作 CLI 或 MCP 服务使用，[不会让你的私有代码受 AGPL 约束](https://www.gnu.org/licenses/agpl-3.0.html#section2)。顶层 [`skills/`](skills/)、[`sites/*.yaml`](sites/) 与 [`npx` 启动器](npm/faster-mac-use/) 均按 **MIT** 授权且**免签 CLA**。

- **真后台零打扰** — Chrome MV3 主动桥接后台 `"Agent"` 标签组（Chrome 144 零远程调试弹窗）+ Swift `AXObserver` 守护进程。[五组实测](benchmarks/results/latest_benchmark.md)中鼠标偏移 **0.0 px**、焦点切换 **0 次**。
- **零标签页极速** — 重复站点自动降维成 `fmu site` / 复用 MV3 直跑 `171+` 个 `fmu opencli` 站点。[中位耗时](#工具对比)：无头 **84.5 ms**、原生 AX **137.8 ms**、零标签页 HTTP **300.2 ms**、已登录 Chrome **540 ms**。
- **省 78%–94% Token** — 7 天 23,186 次实测平均每次仅 **404.3 token**；[10 步网页任务](benchmarks/results/latest_benchmark.md)累计 **5,161 tok**，对比 `agent-browser`（23,288）和 `Playwright MCP`（231,305）。

[在线交互体验](https://clifan.com/faster-mac-use/) · [3 行实战命令](#试用命令行) · [4 个 MIT 技能](skills/) · [内置站点配置](sites/) · [接入客户端](#接入客户端) · [工具对比](#工具对比)

[四条路径与权限](docs/routes.zh-CN.md) · [录制说明](docs/background-demo.md) · [FMU 与 Cua Driver 配对实测](benchmarks/paired/README.md)

## 试用命令行

用 `uv tool install faster-mac-use` 或 `brew install lifan-builds/tap/fmu` 安装。只想试一条命令的话，把下面的 `fmu` 换成 `uvx faster-mac-use` 即可。

```sh
# 1. 一行直跑 171+ 热门站点（HN、B站、Reddit、小红书、V2EX）— 0 额外插件/守护进程
fmu opencli hackernews top --limit 5

# 2. 把高频站点降维成 0 标签页 ~300 ms CLI（也可直接导入 sites/*.yaml）
fmu headlessify probe https://linux.do/latest.json && fmu site linux-do latest --limit 5

# 3. 授予辅助功能权限后，让计算器在后台算出 7 × 6
fmu app Calculator click 7 Multiply 6 Equals
```

网页交互同样支持终端快捷命令（`fmu open <url>`、`fmu snapshot -i`、`fmu click @u2`、`fmu diff`、`fmu close`），每次操作直接返回 `+/~/-` 增量，无变化时 `diff` 仅需约 `2 ms`。Homebrew 7 需先查看[配方](https://github.com/lifan-builds/homebrew-tap/blob/main/Formula/faster-mac-use.rb)，确认后执行 `brew trust --formula lifan-builds/tap/faster-mac-use`。

### 首次设置与权限

在终端运行 `fmu onboard`，或用 `fmu onboard --web` 打开仅本机可访问的 `/setup` 页面。按需选择 `web`、`chrome`、`native` 或 `capture`。想单独检查网页环境，可以运行 `fmu doctor --task web`。检查时不会弹出权限申请。

- **公开网页和已登录的 Chrome** 都不需要辅助功能或屏幕录制权限。如果找不到无头浏览器，运行 `uvx playwright install chromium`。要用 Chrome 里的登录状态，先运行 `fmu extension install`，再到 `chrome://extensions` 开启开发者模式，点「加载已解压的扩展程序」，选择 `~/.fmu/extension`。最后用 `fmu doctor --task chrome` 检查连接。
- **原生应用** 需要辅助功能权限。首次编译助手需要 Xcode 命令行工具。可以在设置页申请权限，也可以运行 `fmu doctor --task native --fix --only ax --wait`。在「隐私与安全性 → 辅助功能」或系统跳转的保护设置页核对应用名称，可能是终端或 IDE。只给你信任的应用授权。
- **窗口截图和图像文字识别（OCR）** 另需屏幕录制权限。按需运行 `fmu doctor --task capture --fix --only capture --wait` 申请。不开启也能用常规辅助功能操作。

用 `fmu tabs status` 查看各个 Chrome 配置文件中由 Agent 打开的标签页。运行 `fmu tabs cleanup --dry-run` 可预览哪些会被清理。

## 接入客户端

在支持 stdio MCP 的客户端里，把命令设为 `uvx`，参数依次填 `faster-mac-use` 和 `mcp`。进程启动后会等待客户端输入。如果配置文件使用 `mcpServers`，合并下面这条记录即可。

```json
{"mcpServers":{"faster-mac-use":{"command":"uvx","args":["faster-mac-use","mcp"]}}}
```

| 客户端 | 接入方式 |
| --- | --- |
| Claude Code | `claude mcp add faster-mac-use -- uvx faster-mac-use mcp` |
| Codex | `codex mcp add faster-mac-use -- uvx faster-mac-use mcp` |
| Cursor / Windsurf | 在 MCP 设置中添加上面的 stdio 配置。 |
| OpenClaw | 直接使用上面的终端命令，或配置 stdio MCP 桥接。 |
| Antigravity | 运行 `uvx faster-mac-use setup --antigravity`，将原生插件、MCP 配置、技能和路由规则安装到 `~/.gemini/config/plugins/faster-mac-use/`。下一轮对话生效。 |
| DeepSeek Harness | 运行 `uvx faster-mac-use setup --dsh` 安装共享技能并注册桌面版 MCP。 |

用 `uvx faster-mac-use setup --all` 安装 [browser-routing 技能](.agents/skills/browser-routing/SKILL.md)。加 `--with-autofill` 可同时接入 [Agent Autofill](https://github.com/lifan-builds/agent-autofill)，加 `--dry-run` 可先查看将写入的文件。

## 工具对比

| 工具 | 常见用途 | FMU 的做法 |
| --- | --- | --- |
| **Faster Mac Use** | 同一会话操作已登录的 Chrome DOM 和 macOS 辅助功能（AX） | [本地回放](docs/background-demo.md)中鼠标偏移 **0.0 px**，增量读取耗时 **2.0 ms**，HTTP 返回的订单数据约 **8 token**。 |
| [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) | 用 DevTools 检查运行中的浏览器 | MV3 扩展主动连接本机，Chrome 144 远程调试授权弹窗 **0 次**。 |
| [agent-browser](https://github.com/vercel-labs/agent-browser) | 通过终端操作带编号的网页元素 | `snapshot` 和 `diff` 共用编号，实测平均每次调用约 **404.3 token**。 |
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) | 通过无障碍树快照操作页面 | 首次快照后只读变化的行。参见[十步任务对比](README.md#benchmarks)。 |
| [Browser Use](https://github.com/browser-use/browser-use) | 运行浏览器智能体 | 由现有智能体决定步骤，FMU 执行操作。 |
| [OpenCLI](https://github.com/jackwener/OpenCLI) | 按站点调用命令 | `fmu opencli` 复用扩展接入 **171+ 个站点**。`fmu site` 的 HTTP 读取中位耗时 **300.2 ms**，打开 **0 个标签页**。 |
| [Peekaboo](https://github.com/openclaw/Peekaboo) | 操作原生 Mac 应用，读取屏幕内容 | 一次请求可以组合 AX、本地 OCR 和网页 DOM。 |
| [Cua](https://github.com/trycua/cua) | 桌面自动化和虚拟机 | 直接使用当前 Mac 上的应用和浏览器登录状态。 |

表中数据来自 FMU，各项目链接介绍对应工具的用法。截至 **2026 年 12 月 13 日**，`fmu --perf 7` 的七天样本共 **23,186 次调用**，有快照记录的结果里 **77.5%** 只返回变化或标记未变化。无头浏览器、原生 AX、已登录 MV3 和零标签页 MV3 fetch 的中位耗时分别为 **84.5、137.8、540.0 和 375.0 ms**。性能日志只保存在本机。

在[十步网页任务](benchmarks/results/latest_benchmark.md)中，实跑 agent-browser 的累计输入为 23,288 token，耗时 1,608 ms。FMU 使用 DOM 增量更新，累计输入为 5,161 token，耗时 281 ms。两者的鼠标偏移和焦点切换均为零。报告里的 Codex 和 Playwright MCP 数据由协议模拟得出。

### [v1.0.2 更新](CHANGELOG.md#102-2026-12-16)

- 辅助功能读不到按钮文字时，按名称点击可以对目标窗口重新做 OCR。不可变的 `SnapshotToken` 把目标绑定到对应窗口和快照。快照过期或有多个匹配项时，FMU 会拒绝点击。
- v2 标签页记录按 Chrome 配置文件分开保存，重启后依然有效。FMU 会清理闲置或所属进程已退出的标签页。用户接手过的验证码页面，只有在确认所属进程已退出、保留期已满且宽限期已过后，才会解除这层保护。
- 用 `fmu onboard --task native` 检查原生应用环境，用 `fmu update` 主动升级。日常运行 CLI 和 MCP 时，更新提示只读取本地缓存。
- 仓库新增 4 个 MIT 技能、10 个站点适配器示例、npm 启动器和 Agent Autofill Core 使用指引。测试使用隔离的用户目录。发布脚本统一更新 10 份版本信息，并在校验 PyPI 源码包后自动更新 Homebrew 配方。

## 为什么要把 `faster-mac-use` 和 `browser-routing` 打包在一起？

光装一个快引擎往往不够：没有路由技能约束时，Agent 还是会习惯性去调内置的慢速浏览器子代理，或者看个 YouTube 字幕也要开网页、每点一下塞一个 `wait(3000)`、每步重读整棵 DOM 树、跑完留一屏幕孤儿标签页。

把 **`faster-mac-use`（执行引擎）** 和 **[`browser-routing`](.agents/skills/browser-routing/SKILL.md)（调度大脑）** 绑在一起后，每类真实交互都能直接走最快通道：

| 任务类型 | `browser-routing` 路由去向 | 实测速度 / 开销 |
| --- | --- | --- |
| **结构化数据 / Git / 接口** | 优先 CLI / API / 本地 MCP（`gh`、`curl` 等） | `0` 浏览器 token |
| **高频复用站点** | `fmu site` / `cua.fetch()`（自动学习的 T1 `curl_cffi` 与 T2 零标签页 MV3 SW 抓取） | **`300–375 ms` p50**，`0` 标签页 |
| **171+ 热门站点适配器** | `fmu opencli` / `cua.opencli()`（复用 FMU MV3 扩展直连 [`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI)） | `0` 额外扩展/守护进程；公开命令 `0` 标签页 |
| **YouTube / B站 视频内容** | `youtube_transcript_api` + oEmbed / `yt-dlp --skip-download` | 约 `1.5s`，不开网页 |
| **公开信息检索** | 先用内置 `search_web`，只打开选中的目标页 | 不在搜索结果页瞎点 |
| **公开页 / 本地前端调试 QA** | `fmu` headless + `setViewport()` + `layoutAudit()` + `errors()` | **`84.5 ms` p50** |
| **已登录 Chrome / 扩展管理** | `fmu` MV3 扩展桥接（`ws://127.0.0.1:19222/ext`）后台标签组 | **`540.0 ms` p50**（实测） |
| **原生 Mac 应用与 `<canvas>`** | Swift `AXObserver` 守护进程 + Apple Silicon `Vision` 本地 OCR | **`<1 ms`** 脏子树 diff，`0` 视觉 token |
| **表单 / 登录 / 结账 / 验证码** | `tab.prepareAutofill()` + [`agent-autofill`](https://github.com/lifan-builds/agent-autofill)（`--with-autofill`） | **1 轮** `@uid` 匹配 + 零 FDA 短信/邮件验证码 |
| **CAPTCHA / 反爬人机验证** | 可见 Chrome 中自动处理，失败后可在原标签页人工接管 | 支持复选框、本地视觉和可选的第三方服务 |

### CAPTCHA 自动求解与同标签页接管

FMU 在页面内识别 reCAPTCHA、hCaptcha、Cloudflare challenge/Turnstile、FunCaptcha/Arkose、GeeTest、Friendly Captcha、MTCaptcha、DataDome、AWS WAF 和常见 CAPTCHA 拦截页，并能**就地自动求解 checkbox 阶段的 reCAPTCHA/hCaptcha/Turnstile**——与 browser-use 云端浏览器相同的页内求解模式，但运行在你本机真实 Chrome 中。checkbox 求解无需 solver API key，无需 agent 分支：普通 `waitFor` 即可自动完成。

可见 MV3/CDP Chrome 中出现验证码时，`waitFor` 自动执行：

1. **软求解**：对 widget checkbox 派发可信 CDP 点击（包括 Turnstile 的封闭 shadow 组件和 Cloudflare "Just a moment" 页面）——在热身的真实 Chrome 配置下可直接通过大多数 checkbox 挑战；
2. **Solver 服务**（可选，付费）：若挑战在 `captchaSolveGraceMs`（默认 8000 ms）内未通过且已配置 key，自动提取 sitekey 与页面参数、向你自己的 CapSolver/2Captcha/Anti-Captcha/CapMonster 账户提交任务、把返回 token 注入同一页面并触发 provider 回调。支持 reCAPTCHA v2（含 Enterprise）和 Turnstile 组件；这些服务商均已不再支持 hCaptcha；
3. **本地视觉**（可选，免费）：针对 reCAPTCHA 图片网格，FMU 读取挑战 frame，并点击由 [vision-ai-recaptcha-solver](https://github.com/DannyLuna17/VisionAIRecaptchaSolver) 的 YOLO 模型选出的格子；模型运行在隔离的 `~/.fmu/captcha-vision` venv 中。通过 `fmu setup --captcha-vision` 启用（约 1.2 GB，无需 API key）。两者都配置时排在 solver 服务之后，未配置 key 时单独运行；
4. **Agent 视觉**（兜底，reCAPTCHA 图片网格）：若网格仍未通过，该步骤把题目和约 400 px 的网格截图交给驱动 agent，agent 用 `tab.captchaTiles([...])` 作答（从 1 开始、按行编号；动态网格用 `verify:false`，换一题用 `reload:true`）。FMU 点击并提交，返回 `solved` 或下一轮截图。可用 `agentVision:false` 关闭；
5. **人工接管**（兜底）：否则在固定的同会话标签页内等待用户可见完成（默认 120000 ms），然后以新的 timeout 自动恢复原流程。

```javascript
// 显式原语（browser-use 风格）——按需执行完整流水线：
await tab.solveCaptcha(120000);           // solved via checkbox-click | solver-service | local-vision | human-handoff
```

Solver 配置：`fmu setup --captcha-solver capsolver` 会提示输入 key（或从 stdin 读取），通过服务商余额接口校验后写入 `~/.fmu/captcha_solver.json` → `{"provider": "capsolver", "api_key": "..."}`，或环境变量（`FMU_CAPTCHA_SOLVER` + `CAPSOLVER_API_KEY` 等，`FMU_CAPTCHA_SOLVER_HOST` 支持兼容/自建端点）。solver 任务由你自己的第三方账户付费并作用于你的真实会话。

控制项：step 级 `captchaSolve: false` 关闭自动求解，`captchaHandoff: false` 恢复立即失败，headless 默认立即失败（headless solver 流程请用显式 `solveCaptcha`）。`captchaStatus()` 与 `waitForCaptchaClear()` 仍可用于显式分支。FMU 不会刷新或替换挑战，也不会使用真实会话以外的浏览器。

### 高频站点无头化（`fmu headlessify` / `fmu site`）与 `fmu opencli`（171+ 站点）

- **自动学习零标签页适配器（`fmu headlessify` / `fmu site`）：** 后台自动把高频只读 JSON 接口沉淀为脱敏的 `~/.fmu/sites/<domain>.yaml`（支持 T1 `curl_cffi` 直连、T2 零标签页 Chrome MV3 Service Worker `cua.fetch()` 与 T3 页内 `tab.fetch()`，写操作默认 dry-run 并强制 `--confirm-write`）。
- **零额外插件运行 1,291 条 OpenCLI 命令（`fmu opencli`）：** 通过[本地 CDP 中继](src/fmu/cdp_relay.py) 和 `OPENCLI_CDP_ENDPOINT`直接复用 FMU 现有 MV3 扩展运行 [`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI)（Apache-2.0，覆盖 B站、小红书、X/Twitter、Reddit、V2EX、LINUX DO、一亩三分地、Hacker News 等 171+ 站点），**无需安装第二个 Chrome 扩展，无需常驻 OpenCLI daemon**；公开命令 `0` 标签页，登录态/签名 SPA 命令按需拉起 1 个后台 `"Agent"` 标签页并在结束后自动关闭。
- **2026 W3C WebMCP 支持：** 原生支持 `document.modelContext` / `navigator.modelContext`、Chrome `navigator.modelContextTesting`、声明式 `<form toolname>` 表单工具及本地可复用 Virtual WebMCP 宏（`~/.fmu/macros/`）。

```bash
# 零标签页直接跑已无头化的高频接口（如 B站/Reddit/LINUX DO，约 0.4–0.8s）
fmu site linux-do latest --limit 10 --json

# 无需第二个扩展直接调用 171+ OpenCLI 适配器
fmu opencli list
fmu opencli hackernews top --limit 2
fmu opencli bilibili creator-stats BV1pFkrzkENm
```

## 局限说明

- 原生 Swift `AXObserver` 和 Apple Silicon `Vision.framework` OCR 仅支持 macOS（需要给终端开辅助功能权限）。
- 操控已登录 Chrome 后台标签页需要加载仓库内附带的本地未打包 MV3 扩展（`~/.fmu/extension`）；无头模式 `headless` 无需扩展即可直接跑。
- 运行 `fmu update --check` 检查新版本，运行 `fmu update` 升级并同步已安装的技能、插件和 Chrome 桥接扩展。只想升级软件包时，加上 `--no-setup`。CLI 和 MCP 会根据上次检查的结果提示更新，设置 `FMU_NO_UPDATE_CHECK=1` 可关闭提示。

## 社区与开源协议

仅在本机把 `fmu` 当作 CLI 或 MCP 服务使用，[不会让你的私有代码仓库受 AGPL 约束](https://www.gnu.org/licenses/agpl-3.0.html#section2)。顶层技能包（`skills/**`）、社区站点适配器（`sites/*.yaml`）及 `npx` 启动器（`npm/faster-mac-use/`）单独按 **MIT** 协议授权且**免签 CLA**。

感谢 [LINUX DO](https://linux.do) 社区的开源氛围与技术交流支持。

核心引擎与扩展基于 [AGPL-3.0-only](LICENSE) 开源，并附带 [ATTRIBUTION.md](ATTRIBUTION.md) 中的 Section 7 署名条款；仅修改核心代码（`src/`、`extension/`）的 PR 需一次性签署 [CLA](CLA.md)，站点配置 / 技能 / 文档 PR 无需签署。觉得顺手的话，欢迎点个 Star 支持一下。

[![10-second Agent Autofill demo](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/agent-autofill-demo-10s.gif)](https://github.com/lifan-builds/agent-autofill)

**[在 GitHub 给 Faster Mac Use 点 Star](https://github.com/lifan-builds/faster-mac-use)** · 搭配 **[Agent Autofill](https://github.com/lifan-builds/agent-autofill)**，安全完成表单填充和一次性登录交接。
