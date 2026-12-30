<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/wordmark-light.svg">
  <img alt="Faster Mac Use — FMU × Site2CLI × Agent Autofill" src="docs/assets/wordmark-light.svg" width="320">
</picture>

[![PyPI](https://img.shields.io/pypi/v/faster-mac-use?style=flat-square&label=PyPI&labelColor=101c26&color=095c49)](https://pypi.org/project/faster-mac-use/) [![GitHub Stars](https://img.shields.io/github/stars/lifan-builds/faster-mac-use?style=flat-square&label=Stars&labelColor=101c26&color=0b6bcb)](https://github.com/lifan-builds/faster-mac-use/stargazers) ![macOS Python 3.10+](https://img.shields.io/badge/macOS-Python%203.10%2B-1e293b?style=flat-square&labelColor=101c26) &nbsp;·&nbsp; [English (README.md)](README.md) · [在线交互体验](https://clifan.com/faster-mac-use/)

**面向 macOS 的后台优先 Agent 执行引擎（`FMU × Site2CLI × Agent Autofill`）** —— 在你继续打字时以 **0.0 px 鼠标偏移**后台驱动已登录 Chrome 与原生 Mac 应用，把高频站点编译成**零标签页 CLI**，并在**不暴露明文凭证给模型**的前提下完成表单自动填充与 2FA。

```sh
npx skills add lifan-builds/faster-mac-use   # 一键安装 4 个 MIT Agent 技能（Claude Code / Cursor / Codex / OpenClaw）
uvx faster-mac-use mcp                       # 直接启动 stdio MCP（或：brew install lifan-builds/tap/fmu）
fmu site install --pack starter              # 离线安装 16 个公开站点 CLI；也可运行 fmu opencli hackernews top --limit 5
```

> **直接复制发给任意编程 Agent：** `安装 faster-mac-use（运行 npx skills add lifan-builds/faster-mac-use 和 uvx faster-mac-use mcp），用 fmu doctor 验证环境，后续后台操作 Chrome、零标签页站点 CLI 与原生 Mac 应用统一走 fmu。`

[![1× 原速 Mac 分屏实录：左侧持续前台编码，右侧由 fmu 后台驱动已登录 Chrome 与系统计算器，鼠标偏移 0.0 px](docs/assets/fmu-background.webp)](https://clifan.com/faster-mac-use/)

## 三阶段本地架构：FMU × Site2CLI × Agent Autofill

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
  <img alt="FMU × Site2CLI × Agent Autofill macOS 三阶段本地流水线" src="docs/assets/architecture-light.svg" width="100%">
</picture>

## <a id="工具对比"></a>改造前后对比（Before vs. After）

| 改造前（传统浏览器自动化 / 堆叠 MCP） | 改造后（`FMU × Site2CLI × Autofill`） |
| --- | --- |
| 抢占前台窗口焦点、移动物理鼠标、触发 Chrome 144 远程调试授权弹窗（`Playwright MCP` / `chrome-devtools-mcp`） | 5 组实测全程 **0.0 px** 鼠标偏移、**0 次**焦点切换、**0 次** Chrome 144 弹窗（50 Hz [`BackgroundIntrusionGuard`](benchmarks/guard.py) 验证） |
| 10 步网页任务消耗 **231,305 tok** / **1,850 ms**（`Playwright MCP`）或 **23,288 tok** / **1,608 ms**（实跑 `agent-browser`） | DOM 增量仅 **5,161 tok** / **281 ms**，WebMCP 仅 **3,382 tok** / **104 ms**（**省 78%–98% Token**；23,186 次实测平均 404.3 tok/次） |
| 每次高频站点查询都要重新开标签页并倾倒整棵 ARIA 树 | **0 标签页**、**300.2 ms 中位耗时**（`fmu site` HTTP，约 8 tok 载荷）+ 复用同一 MV3 扩展直跑 **171+ 站点**（`fmu opencli`） |
| 3 Agent 并行（25 操作）需 25 轮串行，消耗 **293,950 tok** / **4,850 ms**，单鼠标互相冲突 | **3,590 tok** / **626 ms**，2 轮完成 3 路虚拟光标并行操作 Chrome + 原生 Mac AX |
| 耗费 5–7 轮抓取 `<input>` 属性，并把明文密码塞进模型上下文 | **1 轮** `tab.prepareAutofill()` 生成无值 `@uid` 映射 + 系统钥匙串保险库（[`agent-autofill`](https://github.com/lifan-builds/agent-autofill)）+ 零 FDA 短信/邮件 2FA |
| 执行过程难以复盘（[完整 5 组基准报告](benchmarks/results/latest_benchmark.md)） | [![零标签页 CLI 实测](docs/assets/fmu-zero-tab-cli.webp)](docs/background-demo.md) · [`fmu replay` 轨迹动画](docs/assets/replay-demo.svg) |

*数据来源：2026 年 12 月 13 日实跑 FMU 与 `agent-browser` 及协议参考基准（`o200k_base`）；`fmu --perf 7` 七天 23,186 次实测中位耗时：无头 **84.5 ms**、原生 AX **137.8 ms**、HTTP 站点 **300.2 ms**、零标签页 MV3 抓取 **375.0 ms**、已登录 Chrome **540.0 ms**，**77.5%** 返回增量或未变化。延伸阅读：[路线与权限矩阵](docs/routes.zh-CN.md) · [录制说明](docs/background-demo.md) · [架构与基准详情](docs/architecture_and_benchmarks.md) · [FMU vs Cua Driver](benchmarks/paired/README.md) · [v1.0.2 更新日志](CHANGELOG.md#102-2026-12-16)。*

<details>
<summary><strong>接入 Agent 客户端与权限说明</strong>（Claude Code / Codex / Cursor / Antigravity / DeepSeek Harness）</summary>

常驻安装请运行 `uv tool install faster-mac-use` 或 `brew install lifan-builds/tap/fmu`（Homebrew 7 需先审阅[配方](https://github.com/lifan-builds/homebrew-tap/blob/main/Formula/faster-mac-use.rb)并执行 `brew trust --formula lifan-builds/tap/faster-mac-use`）。升级请运行 `fmu update`（`fmu update --check` 仅检查）。

| 客户端 | 接入方式 |
| --- | --- |
| Claude Code | `claude mcp add faster-mac-use -- uvx faster-mac-use mcp`（或订阅 `.claude-plugin/marketplace.json`） |
| Codex | `codex mcp add faster-mac-use -- uvx faster-mac-use mcp` |
| Cursor / Windsurf / stdio MCP | 合并配置：`{"mcpServers":{"faster-mac-use":{"command":"uvx","args":["faster-mac-use","mcp"]}}}` |
| Antigravity | `uvx faster-mac-use setup --antigravity`（加 `--with-autofill` 一并接入 [Agent Autofill](https://github.com/lifan-builds/agent-autofill)） |
| DeepSeek Harness / 全部 | `uvx faster-mac-use setup --dsh` 或 `uvx faster-mac-use setup --all`（可先用 `--dry-run` 预览） |

**首次配置与权限（`fmu onboard` / `fmu onboard --web`）：**
- **公开网页与已登录 Chrome** 无需辅助功能或屏幕录制权限（`fmu doctor --task web`）。连接已登录 Chrome 请执行 `fmu extension install`，在 `chrome://extensions` 打开开发者模式并「加载已解压的扩展程序」选择 `~/.fmu/extension`（`fmu doctor --task chrome`）。
- **原生 Mac 应用**需要辅助功能与 Xcode 命令行工具（`fmu doctor --task native --fix --only ax --wait`）；**窗口截图与像素 OCR** 按需单独申请屏幕录制权限（`fmu doctor --task capture --fix --only capture --wait`）。使用 `fmu tabs status` 与 `fmu tabs cleanup --dry-run` 管理 Agent 打开的标签页。

</details>

<details>
<summary><strong>CLI 实战命令、Site2CLI、171+ OpenCLI 适配器、自动填充与 CAPTCHA</strong></summary>

```sh
fmu opencli hackernews top --limit 5                                  # 复用 FMU 现有 MV3 扩展直跑 171+ OpenCLI 站点
fmu learn https://linux.do/latest.json && fmu site linux-do latest    # 将接口编译为零标签页 CLI；漂移修复：fmu site heal
fmu bench hn-algolia front_page                                       # 基准测试站点适配器延迟与 Token
fmu open https://example.com && fmu snapshot -i && fmu click @u2      # 无头终端交互（无变化时 fmu diff 约 2 ms）
fmu app Calculator click 7 Multiply 6 Equals                          # 后台驱动原生 Mac 计算器
export FMU_TRACE=~/run.jsonl && fmu replay ~/run.jsonl -o run.svg     # 录制并生成自包含 HTML / 循环 SVG 回放
```

- **Site2CLI（`fmu site` / `fmu site mcp`）**：只读适配器自动择优走 T1 直连 HTTP、T2 零标签页 Chrome MV3 Service Worker 抓取或 T3 页内抓取；写操作强制显式确认。内置 16 个公开配置见 [`sites/`](sites/)，4 个 MIT 路由技能见 [`skills/`](skills/)（含 [`browser-routing`](.agents/skills/browser-routing/SKILL.md)）。
- **一轮自动填充（`--with-autofill`）**：`tab.prepareAutofill(purpose)` 一次提取无值 `@uid` 描述、OTP 接管与提交按钮门禁；`tab.applyAutofill(matchedRows, approvedValues)` 批量填入并在用户确认前拒绝点击提交按钮。
- **条件等待与守卫**：支持只读轮询 `tab.waitForValue(expr, ms)` 与超时即停的 `tab.requireWait("Ready", 5000)`（结构化 `steps` 用 `{"waitFor":{"text":"Ready","required":true}}`，长耗时宏可通过 `"timeout": 90` 或 `fmu repl --timeout 90` 放宽请求超时）。
- **CAPTCHA 自动求解与同标签页接管**：在 `waitFor` / `tab.solveCaptcha(120000)` 中按序执行：可信 CDP 复选框点击 → 可选第三方 Solver（`fmu setup --captcha-solver capsolver`）→ 可选免费本地 YOLO 视觉（`fmu setup --captcha-vision`）→ Agent 视觉 `tab.captchaTiles([...])` → 同标签页人工接管（`captchaHandoffTimeoutMs`）。

</details>

<details>
<summary><strong>核心机制、多 Agent 隔离、平台边界与测试</strong></summary>

- **免弹窗驱动已登录 Chrome（[`browser_engine.py`](src/fmu/browser_engine.py)、[`extension/background.js`](extension/background.js)）**：MV3 扩展主动连接 `ws://127.0.0.1:19222/ext`，在独立 `"Agent"` 标签组中启用 CDP 焦点模拟、跨域 iframe 可信输入、不污染剪贴板的富文本编辑以及 `DOM.setFileInputFiles` 无对话框上传。
- **亚毫秒级原生 AX 与本地 OCR（[`fmu_ax.swift`](src/fmu/native/fmu_ax.swift)、[`mac_engine.py`](src/fmu/mac_engine.py)）**：常驻 universal2 Swift 守护进程（`/tmp/fmu-ax.sock`）订阅 `AXObserver` 脏子树通知（`<1 ms` 增量），内置 Apple Silicon `Vision.framework` OCR（零视觉 Token 生成 `@ocr1..@ocrN`），支持可选悬浮画中画监视器（`fmu --live-view on|off`）。
- **有状态 REPL 与 W3C WebMCP（[`cua_runtime.py`](src/fmu/cua_runtime.py)、[`browser_runtime_js.py`](src/fmu/browser_runtime_js.py)）**：单一 `cua` MCP 工具（1,315 schema tok），支持 `{"parallel": [...]}` 多光标并发、W3C WebMCP（`navigator.modelContext`、`<form toolname>`）、本地宏（`~/.fmu/macros/`）、18 tok 过期快照折叠以及基于 `LOCAL_PEERPID` 的多 Agent 标签页隔离（`cua.closeMyTabs()` 绝不误关用户标签页）。
- **平台边界**：原生 `fmu-ax` 与 `Vision.framework` OCR 仅支持 macOS（建议 Apple Silicon / macOS 14+）并需辅助功能权限；操作已登录 Chrome 需加载内置 MV3 扩展（`~/.fmu/extension`），无头模式无需扩展即可运行。

```sh
python3 tests/test_fmu.py && python3 tests/test_headlessify.py && python3 tests/test_opencli_relay.py
PYTHONPATH=src python3 benchmarks/run_benchmarks.py
python3 benchmarks/run_captcha_benchmark.py --repeat 3 --strict
```

</details>

## 开源协议与社区

仅在本机把 `fmu` 当作 CLI 或 MCP 服务使用，[不会让你的私有代码受 AGPL 约束](https://www.gnu.org/licenses/agpl-3.0.html#section2)。核心引擎与扩展基于 [AGPL-3.0-only](LICENSE) 开源并附带 Section 7 署名条款（[ATTRIBUTION.md](ATTRIBUTION.md)）、[NOTICE](NOTICE) 与 [TRADEMARKS.md](TRADEMARKS.md)。顶层 [`skills/`](skills/)、[`sites/*.yaml`](sites/) 与 [`npx` 启动器](npm/faster-mac-use/) 按 **MIT** 授权且免签 [CLA.md](CLA.md)。二次分发或修改版本须保留署名：`Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)`。

感谢 [LINUX DO](https://linux.do) 开源开发者社区的交流与反馈。欢迎按 [CONTRIBUTING.md](CONTRIBUTING.md) 提交贡献。

<!-- mcp-name: io.github.lifan-builds/faster-mac-use -->
