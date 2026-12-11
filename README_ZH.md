# Faster Mac Use (`fmu`) + `browser-routing` 技能包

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

`faster-mac-use` (`fmu`) 是一个面向 macOS 的后台多光标浏览器与原生应用控制引擎，现已直接捆绑 **[`browser-routing` 路由技能](.agents/skills/browser-routing/SKILL.md)** 和 **Antigravity 一键原生插件**。Agent 在 Chrome 后台 `"Agent"` 标签组和原生 Mac 软件里并行操作时，你的物理鼠标纹丝不动（`0.0 px` 偏移）、当前窗口不丢焦点、Chrome 144 无远程调试弹窗，每步返回几百 token 的 `+/~/-` `@uid` 增量 diff，而不是整张截图或几十万 token 的完整 DOM 树。

> **强烈推荐给 Antigravity 用户：** Antigravity 内置的电脑/浏览器子代理跑在独立的沙盒 webview 里，既偏慢又没法复用你平时已登录的 Chrome 标签页。用这一套 `faster-mac-use` + `browser-routing` 打包插件，一条命令就能把 MCP 引擎、五通道路由技能和常驻路由规则一起装进 Antigravity，让它默认走高速后台通道，彻底告别笨重的内置浏览器子代理。

![Faster Mac Use + Browser Routing 5-Lane Agent Harness](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/browser-routing-bundle.png)

## 一行安装（也可以直接把本仓库链接丢给你的 AI 客户端帮你装）

### 1. Antigravity 用户（推荐：一键原生插件）

自动把 `faster-mac-use` MCP + `browser-routing` 技能 + 常驻路由规则装到 `~/.gemini/config/plugins/faster-mac-use/`（不改 `config.json`，下一轮对话自动生效）：

```bash
uvx --from faster-mac-use fmu setup --antigravity

# 或一键安装完整的「Agent Hands + Vault」组合（faster-mac-use + Agent Autofill 自动填表与零 FDA 验证码）：
uvx --from faster-mac-use fmu setup --antigravity --with-autofill
```

### 2. Claude Code / Codex / Cursor 用户

```bash
# 安装 browser-routing 技能到 ~/.agents/skills 以及已检测到的客户端目录（加 --with-autofill 同时配好 agent-autofill）
uvx --from faster-mac-use fmu setup --all --with-autofill

# 注册 MCP 服务
claude mcp add faster-mac-use -- uvx --from faster-mac-use fmu mcp
codex mcp add faster-mac-use -- uvx --from faster-mac-use fmu mcp
```

### 3. DeepSeek Harness（dsh）桌面版用户

一键安装 `browser-routing` 技能（`~/.agents/skills`）并写入 `~/.dsh/profiles/desktop/cordis.patch.yml`（保存即热加载、无需重启；新会话中出现 `mcp__faster-mac-use__cua` 工具）：

```bash
uvx --from faster-mac-use fmu setup --dsh
```

也可手动配置（运行 `uvx --from faster-mac-use fmu setup --skill-only` 后在 `~/.dsh/profiles/desktop/cordis.patch.yml` 中添加以下条目，若原文件仅有占位 `[]` 请直接替换）：

```yaml
- insert:
    - id: mcp-faster-mac-use
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: "faster-mac-use"
        transport: "stdio"
        command: "uvx"
        args: [ "--from", "faster-mac-use", "fmu", "mcp" ]
        startupTimeoutMs: 120000
```

操控已登录 Chrome 后台标签页还需一次性加载仓库内附带的本地未打包 MV3 扩展（`extension/`）：打开 `chrome://extensions` → 开启开发者模式 → 加载已解压的扩展程序 → 选择该 `extension` 目录。

### 4. 五秒体验（不抢焦点、零安装）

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
| **高频复用站点** | `fmu site` / `cua.fetch()`（自动学习的 T1 `curl_cffi` 与 T2 零标签页 MV3 SW 抓取） | **`~370 ms` p50**，`0` 标签页 |
| **171+ 热门站点适配器** | `fmu opencli` / `cua.opencli()`（复用 FMU MV3 扩展直连 [`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI)） | `0` 额外扩展/守护进程；公开命令 `0` 标签页 |
| **YouTube / B站 视频内容** | `youtube_transcript_api` + oEmbed / `yt-dlp --skip-download` | 约 `1.5s`，不开网页 |
| **公开信息检索** | 先用内置 `search_web`，只打开选中的目标页 | 不在搜索结果页瞎点 |
| **公开页 / 本地前端调试 QA** | `fmu` headless + `setViewport()` + `layoutAudit()` + `errors()` | **`49–198 ms` p50** |
| **已登录 Chrome / 扩展管理** | `fmu` MV3 扩展桥接（`ws://127.0.0.1:19222/ext`）后台标签组 | **`90.5 ms` p50**（实测） |
| **原生 Mac 应用与 `<canvas>`** | Swift `AXObserver` 守护进程 + Apple Silicon `Vision` 本地 OCR | **`<1 ms`** 脏子树 diff，`0` 视觉 token |
| **表单 / 登录 / 结账 / 验证码** | `tab.prepareAutofill()` + [`agent-autofill`](https://github.com/lifan-builds/agent-autofill)（`--with-autofill`） | **1 轮** `@uid` 匹配 + 零 FDA 短信/邮件验证码 |
| **CAPTCHA / 反爬人机验证** | 可见 Chrome 中自动同标签页人工接管/恢复 | 识别 provider/stage；不点击、不注入 token、不换浏览器 |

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
- **零额外插件运行 1,291 条 OpenCLI 命令（`fmu opencli`）：** 通过本地临时 `OPENCLI_CDP_ENDPOINT` 中继（`src/fmu/cdp_relay.py`）直接复用 FMU 现有 MV3 扩展运行 [`jackwener/OpenCLI`](https://github.com/jackwener/OpenCLI)（Apache-2.0，覆盖 B站、小红书、X/Twitter、Reddit、V2EX、LINUX DO、一亩三分地、Hacker News 等 171+ 站点），**无需安装第二个 Chrome 扩展，无需常驻 OpenCLI daemon**；公开命令 `0` 标签页，登录态/签名 SPA 命令按需拉起 1 个后台 `"Agent"` 标签页并在结束后自动关闭。
- **2026 W3C WebMCP 支持：** 原生支持 `document.modelContext` / `navigator.modelContext`、Chrome `navigator.modelContextTesting`、声明式 `<form toolname>` 表单工具及本地可复用 Virtual WebMCP 宏（`~/.fmu/macros/`）。

```bash
# 零标签页直接跑已无头化的高频接口（如 B站/Reddit/LINUX DO，约 0.4–0.8s）
fmu site linux-do latest --limit 10 --json

# 无需第二个扩展直接调用 171+ OpenCLI 适配器
fmu opencli list
fmu opencli hackernews top --limit 2
fmu opencli bilibili creator-stats BV1pFkrzkENm
```

### 7 天真实生产遥测（`fmu --perf 7`）

来自日常 Antigravity 高强度使用的 **16,190 次真实调用**（非玩具 benchmark）：
- **紧凑 diff / unchanged 命中率：** **`79.2%`**（`9,535` 次未变化 + `3,052` 次增量 diff 对比 `3,313` 次快照；平均单次 `884.4` tokens）。
- **分通道中位延迟：** 已登录 Chrome MV3 **`90.5 ms`**（`13,832` 次） · headless Playwright **`197.9 ms`**（`961` 次） · 零标签页 `headlessify` HTTP/MV3 **`372–374 ms`**（`238` 次） · 原生 macOS AX **`374.9 ms`**（`1,107` 次）。
- **单回合批量执行：** `15,286` 次有状态 REPL 链式调用 + `555` 次批量 steps + `82` 次多光标并行调用 + `3,754` 次严格 CSP 缓存直通。

## 局限说明

- 原生 Swift `AXObserver` 和 Apple Silicon `Vision.framework` OCR 仅支持 macOS（需要给终端开辅助功能权限）。
- 操控已登录 Chrome 后台标签页需要加载仓库内附带的本地未打包 MV3 扩展（`extension/`）；无头模式 `headless` 无需扩展即可直接跑。
- **后台自动更新与技能/插件同步默认开启**（支持 `uvx`、`uv tool`、`pipx` 和可写 `pip` 安装，本地 `git` 仓库、Homebrew 与 CI 自动跳过）；可随时运行 `fmu update` 立即更新，或设置 `DISABLE_AUTOUPDATER=1` / `FMU_NO_AUTO_UPDATE=1` 关闭自动更新。

## 社区与开源协议

感谢 [LINUX DO](https://linux.do) 社区的开源氛围与技术交流支持。

本项目基于 [AGPL-3.0-only](LICENSE) 开源，并附带 [ATTRIBUTION.md](ATTRIBUTION.md) 中的 Section 7 署名条款；向本仓库提交 PR 需一次性签署 [CLA](CLA.md)。觉得顺手的话，欢迎点个 Star 支持一下。
