# Faster Mac Use (`fmu`) + `browser-routing` 技能包

[English README](README.md)

[![PyPI](https://img.shields.io/pypi/v/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![Downloads](https://img.shields.io/pypi/dm/faster-mac-use)](https://pypi.org/project/faster-mac-use/) [![GitHub stars](https://img.shields.io/github/stars/lifan-builds/faster-mac-use?style=flat)](https://github.com/lifan-builds/faster-mac-use/stargazers) [![Glama Score](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use/badges/score.svg)](https://glama.ai/mcp/servers/lifan-builds/faster-mac-use)

**我们想把 `fmu` 做成 Mac 上最稳定、最快、最省 Token 的 Computer Use 套件。**

Claude Code、Codex、Cursor、Windsurf、OpenClaw 和 Antigravity 可以在后台操作已登录的 Chrome 和原生 Mac 应用，你可以继续打字。

- **稳定** — 用 Chrome MV3 桥接网页 DOM，通过 macOS 辅助功能（AX）访问原生应用，按稳定编号定位控件。[五组实测](benchmarks/results/latest_benchmark.md)中，鼠标偏移 **0.0 px**，前台焦点切换 **0 次**。
- **快** — 用一段 `cua` 脚本批量执行操作。[单次调用的中位耗时](#工具对比)为无头 Chromium **84.5 ms**、原生应用 **137.8 ms**、已登录 Chrome **540 ms**。
- **省 Token** — 七天内的 23,186 次调用，平均每次输出约 **404.3 token**。同一项[十步网页任务](benchmarks/results/latest_benchmark.md)中，FMU 的 DOM 增量更新比 agent-browser 快照少用 **78%** 的累计输入 token。

用 [uv](https://docs.astral.sh/uv/) 启动 MCP 服务。

```sh
uvx faster-mac-use mcp
```

[![本地实测回放，增量读取 2.0 ms，订单数据约 8 token，鼠标偏移 0.0 px](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/fmu-background.webp)](docs/background-demo.md)

[回放说明](docs/background-demo.md) · [试用命令行](#试用命令行) · [接入客户端](#接入客户端) · [工具对比](#工具对比)

[四条路径与权限](docs/routes.zh-CN.md) · [关掉标签页再查一次](examples/cookbook/README.md) · [FMU 与 Cua Driver 配对实测](benchmarks/paired/README.md)

## 试用命令行

装有 Chrome 的 Mac 可以直接运行下面几条命令。默认使用独立的无头浏览器，无需扩展或登录。

```sh
uv tool install faster-mac-use
fmu open https://example.com
fmu snapshot -i
fmu diff
fmu close
```

用 [Homebrew](https://github.com/lifan-builds/homebrew-tap) 安装时，把第一行换成 `brew install lifan-builds/tap/fmu`。Homebrew 7 需要先查看[配方](https://github.com/lifan-builds/homebrew-tap/blob/main/Formula/faster-mac-use.rb)，确认后运行 `brew trust --formula lifan-builds/tap/faster-mac-use`。

按实际快照中的编号操作，例如 `fmu click @u2` 或 `fmu fill @u3 "上海"`。也可以直接写按钮或输入框的名称。每次操作都会返回变化，所以紧接着运行 `diff` 可能显示 `unchanged`。

- **已登录的 Chrome** — 运行 `fmu extension install`。在 `chrome://extensions` 开启开发者模式，点「加载已解压的扩展程序」，选择 Finder 中显示的 `~/.fmu/extension` 文件夹。然后运行 `fmu open https://example.com --chrome`。
- **原生应用** — 打开并清空计算器，试试 `fmu app Calculator click 7 Multiply 6 Equals`。按提示授予辅助功能权限。首次运行原生功能需要 Xcode 命令行工具。
- **检查环境** — 运行 `fmu doctor` 或 `fmu doctor --json`。缺少辅助功能权限时，`fmu doctor --fix` 会打开对应的系统设置。如果没有 Chrome 或 Chromium，先运行 `uvx playwright install chromium`。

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

**[v0.6–v1.0 更新](CHANGELOG.md)** · v0.6 支持同标签页接管，v0.7–0.9 增加自动处理验证码、本地视觉、Chrome 配置文件选择和自动填表来源检查。v1.0 增加终端快捷命令、`doctor`、扩展安装引导和直接可用的 `uvx` 入口。还可用 `fmu replay` 回放操作，或用 `fmu headlessify` 学习站点接口。

在[十步网页任务](benchmarks/results/latest_benchmark.md)中，实跑 agent-browser 的累计输入为 23,288 token，耗时 1,608 ms。FMU 使用 DOM 增量更新，累计输入为 5,161 token，耗时 281 ms。两者的鼠标偏移和焦点切换均为零。报告里的 Codex 和 Playwright MCP 数据由协议模拟得出。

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
- **后台自动更新与技能/插件同步默认开启**（支持 `uvx`、`uv tool`、`pipx` 和可写 `pip` 安装，本地 `git` 仓库、Homebrew 与 CI 自动跳过）；可随时运行 `fmu update` 立即更新，或设置 `DISABLE_AUTOUPDATER=1` / `FMU_NO_AUTO_UPDATE=1` 关闭自动更新。

## 社区与开源协议

仅在本机把 `fmu` 当作 CLI 或 MCP 服务使用，[不会让你的私有代码仓库受 AGPL 约束](https://www.gnu.org/licenses/agpl-3.0.html#section2)。独立的 `browser-routing` 技能文档按 MIT 协议授权。

感谢 [LINUX DO](https://linux.do) 社区的开源氛围与技术交流支持。

本项目基于 [AGPL-3.0-only](LICENSE) 开源，并附带 [ATTRIBUTION.md](ATTRIBUTION.md) 中的 Section 7 署名条款；向本仓库提交 PR 需一次性签署 [CLA](CLA.md)。觉得顺手的话，欢迎点个 Star 支持一下。
