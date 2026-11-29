# `faster-mac-use` 跨平台抽象与原生 Windows 移植设计文档

> **状态**：M1–M4 实现与自动验收已完成（Windows CI 117/117、本地 macOS 74/74）；本文件保留设计基线，实际测试证据见 [windows-validation.md](windows-validation.md)。设计基于 `main` 提交 `c11126ee517262b1a3a3f09a038eabf6192d9fbd` 的源码审计。
> **目标仓库**：`Minggle/faster-mac-use-windows`（分支 `feat/windows-support`，兼容上游 `lifan-builds/faster-mac-use` PR 贡献）  
> **许可证与署名**：`AGPL-3.0-only`（含 Section 7 `ATTRIBUTION.md` 要求）

---

## 1. 设计目标、核心原则与兼容性契约

### 2026-11-29 实测后的实现修订

本文件下方的 M1 技术映射表保留原设计背景，以下修订以真实 Windows 测试结果为准：

- 经典 Win32 Button 的 UIA `Invoke` / `BM_CLICK` 会触发窗口激活，因此实际实现对已知标准按钮优先发送 `WM_COMMAND/BN_CLICKED`，自动复选框同步 `BM_GETCHECK/BM_SETCHECK`。Owner-drawn 和未验证按钮样式显式拒绝。
- 标准 Edit / RichEdit、ListBox 的设值、选择和滚动使用对应后台消息。其他框架仍通过 UIA Pattern 控制，未支持的操作显式报错，不回退到全局输入。
- 连接可见 Chrome / Edge 的 CDP 通道使用 `Target.createTarget(background=true)`，避免 Playwright 默认建页激活窗口。
- UIA 线程、WinRT OCR、后台截图、进程/IPC、停止门控与浏览器双通道已经实现；最终通过数量、提交与 CI 链接以 [验证记录](windows-validation.md) 为准。

### 1.1 核心设计原则

1. **Background-First（后台优先）**：所有原生桌面与浏览器操作默认在目标窗口/标签页处于后台或被其他窗口遮挡时完成，不依赖窗口置前。
2. **零/极低光标漂移（Zero Cursor Drift）**：严禁移动系统物理鼠标光标（禁止 `SetCursorPos`、`mouse_event`、`SendInput`），由跨平台 `IntrusionProbe` 以 50Hz（20ms）持续监测并断言无程序化光标漂移。
3. **不抢占用户焦点（Zero Focus Theft）**：严禁调用 `SetForegroundWindow`、`BringWindowToTop`、`SwitchToThisWindow` 或模拟按键唤醒窗口；用户当前前台窗口与输入焦点的完整性是硬性不变量。
4. **多 Agent 并发后台控制**：支持多个会话（`AgentClient` / `sessionLabel`）同时操控彼此隔离的浏览器标签组（`'Agent'` Tab Group）与多个后台原生应用窗口。
5. **严禁前台回退（No Foreground Fallback）**：当 Windows 原生控件既不支持后台 UI Automation（UIA）Control Pattern，也不在安全后台 Win32 窗口消息白名单内时，**必须显式抛出 `UnsupportedBackgroundControlError`**，绝不允许静默回退到前台模拟输入。

### 1.2 上游兼容性契约（Backward Compatibility Contract）

为确保重构成果可干净向上游提交 PR 且 macOS 行为 100% 零回归，以下公开契约必须严格保持不变：

| 契约维度 | 保留要求 | 源码依据 |
|---|---|---|
| **包名与 CLI 入口** | PyPI 包名 `faster-mac-use`，Console Script `fmu = "fmu.cli:main"` | `pyproject.toml:6,30` |
| **CLI 参数与子命令** | `--help`, `--version`, `--status`, `--highlight`, `--stop`, `--resume`, `--live-view`, `--perf`, `--daemon`, `--shutdown`, `mcp`, `setup` 等全部保持一致 | `src/fmu/cli.py:340-498` |
| **MCP 接口契约** | 单一工具 `cua` 及完整 `MCP_TOOL_SCHEMA` 参数字典（含 `code`, `steps`, `parallel`, `surface`, `app`, `url`, `mode`, `sessionLabel`, `closeMyTabs`, `stop`, `resume` 等） | `src/fmu/cua_runtime.py:4021-4079` |
| **Python 公开 API** | `FasterMacUseRuntime`、`CuaNamespace`、`TabHandle`、`AppHandle` 签名与行为不变；保留 `FasterMacUseRuntime.mac` 属性别名指向当前平台 `DesktopBackend`（可新增 `.desktop` 属性，`.mac` 保持等价别名） | `src/fmu/cua_runtime.py:125-312,2903` |
| **兼容垫片** | 保留 `src/fmu/mac_engine.py` 作为薄兼容垫片（re-export `MacNativeEngine` 与停止/状态控制函数），保障 `tests/test_fmu.py` 及外部导入不破 | `src/fmu/mac_engine.py:1-565` |
| **署名与许可证** | `ATTRIBUTION` (`Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)`) 与 `AGPL-3.0-only` 在 `--version`、MCP `serverInfo`、`README` 与源码头严格保留 | `src/fmu/__init__.py:5-6`, `src/fmu/cli.py:277,347` |

---

## 2. 全量 macOS 原生依赖审计与 Windows 技术映射总表

基于对 `main` 分支全部源文件（`fmu_ax.swift`、`mac_engine.py`、`guard.py`、`sessions.py`、`cli.py`、`cua_runtime.py`、`browser_engine.py`、`telemetry.py`、`prefs.py`、`replay.py`、`setup_cmd.py`、`extension/`）的逐行审计，以下为全部 **14 项** macOS/POSIX 原生能力到 Windows 的精确技术映射：

| # | macOS 原生能力与源码位置 | macOS 实现机制 | Windows 目标技术映射 | 关键约束与后台语义说明 |
|---|---|---|---|---|
| **1** | **控件树采集与批量属性读取**<br>`fmu_ax.swift:594-694` | `AXUIElement` + `AXUIElementCopyMultipleAttributeValues` 一次拉取 7 属性（Role, Title, Description, Value, Enabled, Position, Size）；分配 `@aN` / `@oN` / `@xy` UID（上限 `maxRefCache = 4000`），20 个交互角色过滤 | **`UIAutomationCore.dll` (`comtypes`) + `IUIAutomationCacheRequest`（专用无窗 COM MTA 线程）** | 在 `COINIT_MULTITHREADED` 线程通过 `FindAllBuildCache` / `TreeWalker.*BuildCache` 预取 `Name`, `ControlType`, `AutomationId`, `BoundingRectangle`, `IsEnabled`, `IsOffscreen`, `RuntimeId` 及 Pattern 属性；映射并保持 `@aN` / `@oN` / `@xy` 响应契约 |
| **2** | **懒加载无障碍树唤醒**<br>`fmu_ax.swift:792-800` | 对新 `pid` 设置 `AXManualAccessibility = true` 与 `AXEnhancedUserInterface = true` 唤醒 Chromium/Electron/WebKit 控件树 | **标准 `IUIAutomation` 自动唤醒 / `--force-renderer-accessibility`** | Windows Chromium/Electron 在收到 `IUIAutomation` 客户端请求时通常自动构建无障碍树；对于专用浏览器，保持默认跳过网页 DOM（对应 `skipWebArea`），统一走 CDP / MV3 扩展通道 |
| **3** | **增量脏节点事件监听**<br>`fmu_ax.swift:506-533, 702-790, 4812-4855` | 独立 `CFRunLoop` 线程 `"fmu-ax-observer"` 注册 `AXObserver` 9 类通知（Value/Title/Destroy/Create/Window/Focus/Selected/Layout），局部刷新脏叶节点 | **UIA 推送式事件处理器**：`AddAutomationEventHandler`、`AddPropertyChangedEventHandler`、`AddStructureChangedEventHandler` | 注册在专用 COM MTA 线程；回调仅更新 `pidMutationSeq` / `dirtyElements`，严禁在回调内重入调用树遍历或阻塞 UI；退出/reset 时调用 `RemoveAllEventHandlers` |
| **4** | **控件动作与安全设值**<br>`fmu_ax.swift:879-974, 4954-5404` | `kAXPressAction` / `kAXConfirmAction` / `kAXValueAttribute` / `kAXSelectedTextRangeAttribute` + `kAXSelectedTextAttribute`；非主窗口禁用 `CGEvent` 键盘注入 | **UIA Control Patterns 优先 + 经典 Win32 后台消息显式降级**：<br>1) UIA：`InvokePattern`, `ValuePattern`, `SelectionItemPattern`, `TogglePattern`, `ExpandCollapsePattern`, `ScrollPattern`, `RangeValuePattern`, `TextPattern`<br>2) 仅经典 Win32 子窗口（如 `Button`/`Edit`）：`SendMessageTimeoutW(..., SMTO_ABORTIFHUNG)` / `PostMessageW` 发送 `BM_CLICK (0x00F5)`、`WM_SETTEXT (0x000C)` | **明确禁用 `WM_KEYDOWN` / `WM_CHAR` 通用降级**：WinUI 3 / WPF / Electron 依赖焦点与 Dispatcher/Blink 输入管线，后台 `WM_KEYDOWN`/`WM_CHAR` 易被忽略或状态错乱。既不支持 UIA Pattern 也不在安全白名单内的控件直接抛出 `UnsupportedBackgroundControlError` |
| **5** | **PID 级后台键鼠与 `keyMap`**<br>`fmu_ax.swift:1599-1658, 4925-4928` | `CGEvent.postToPid(pid)` 后台投递点击、滚轮、`keyMap` 组合键与 16 UTF-16 分块文本 | **UIA Pattern 优先（`ValuePattern` / `ScrollPattern` / `TextPattern`）**；禁用全局注入 | Windows 不存在通用跨框架的 `postToPid` 等价 API：严禁回退 `SendInput` / `SetCursorPos` / `keybd_event` / `mouse_event`；仅对允许后台滚动/点击的经典 `HWND`（如 `WM_MOUSEWHEEL` 指向具体子窗口且经验证不激活窗口）有限支持，其余抛 `UnsupportedBackgroundControlError` |
| **6** | **应用菜单栏遍历与触发**<br>`fmu_ax.swift:2046-2069, 5031-5040` | 读取 `kAXMenuBarAttribute` 递归遍历 `AXMenu` / `AXMenuItem` 并触发 `kAXPressAction` | **UIA `MenuBar` / `MenuItem`（`ExpandCollapsePattern` + `InvokePattern`）或经典 Win32 `GetMenu` + `WM_COMMAND`** | 现代 Ribbon / 自定义自绘菜单若无 UIA `InvokePattern` 且无标准 `HMENU`，按规则抛 `UnsupportedBackgroundControlError`，不弹出抢焦点菜单 |
| **7** | **应用发现、窗口枚举与后台启动**<br>`fmu_ax.swift:976-1006, 1169-1403` | `CGWindowListCopyWindowInfo` + `NSWorkspace.runningApplications` + `/usr/bin/open -g -a` + `kill(pid, 0)` | **`EnumWindows` + `DwmGetWindowAttribute(DWMWA_CLOAKED=14)` + `GetWindowThreadProcessId` + `QueryFullProcessImageNameW` + `IUIAutomation`**；后台启动用 **`CreateProcessW` + `STARTUPINFOW(STARTF_USESHOWWINDOW, SW_SHOWNOACTIVATE / SW_SHOWMINNOACTIVE)`** | 过滤 `DWMWA_CLOAKED != 0` 的虚拟桌面隐藏/挂起 UWP 窗口；通过 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetExitCodeProcess` 校验存活；后台启动严禁拉起前台焦点 |
| **8** | **后台窗口截屏与 DPI 适配**<br>`fmu_ax.swift:1916-1974` | `ScreenCaptureKit` (`SCShareableContent` + `SCScreenshotManager.captureImage`) | **`user32.PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)` + `gdi32` (`CreateCompatibleDC` / `CreateDIBSection`) + `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)`** | 可在不激活、不置前的情况下完整抓取**被其他窗口遮挡**的 DirectComposition / Chromium / WPF / tkinter 窗口；截屏前强制检查 `IsIconic(hwnd)`（最小化显式报错），并结合 `GetDpiForWindow(hwnd)` 保证坐标缩放一致 |
| **9** | **图像与窗口 OCR**<br>`fmu_ax.swift:1865-1914, 1976-2044`; `browser_engine.py:4970-5042` | Apple `Vision` (`VNRecognizeTextRequest` `.fast` / `.accurate`)，输出 `@ocrN canvas-text "..." (x,y) [wxh]` | **`OcrBackend` → `Windows.Media.Ocr.OcrEngine`**（WinRT `TryCreateFromUserProfileLanguages()` / `SoftwareBitmap` + `RecognizeAsync()`） | 保持 `_OCR_LINE_RE` 兼容输出格式；启动时检测 `AvailableRecognizerLanguages`，若处于无 FOD 语言包的环境（如 `windows-latest` Server Runner），返回明确结构化能力缺失错误，不静默崩溃 |
| **10** | **50Hz 入侵守卫（防焦点/光标漂移）**<br>`guard.py:13-235` | `CoreGraphics` (`CGEventCreate`, `CGEventGetLocation`, `CGEventSourceSecondsSinceLastEventType`) + `/usr/bin/lsappinfo front` | **`IntrusionProbe`**：<br>- `user32.GetCursorPos` → `(x, y)`<br>- `user32.GetForegroundWindow` + `GetWindowThreadProcessId` + `QueryFullProcessImageNameW` → 前台进程标识<br>- `user32.GetLastInputInfo` → 物理输入空闲秒数 | **32 位无符号回绕修正**：`LASTINPUTINFO.dwTime` 为 32 位毫秒值（49.7 天回绕），必须使用 `((kernel32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF) / 1000.0`，**禁止**与 `GetTickCount64()` 直接相减；锁屏/无前台窗时 `GetForegroundWindow()` 返回 `0` 需返回 `None`/空串 |
| **11** | **进程溯源与对端 PID 解析**<br>`sessions.py:33-123` | `libproc.dylib` (`PROC_PIDTBSDINFO`, `PROC_PIDVNODEPATHINFO`) + `SOL_LOCAL / LOCAL_PEERPID` | **`ProcessInspector`**：<br>- `CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS)` + `Process32FirstW/NextW` + `GetProcessTimes` + `QueryFullProcessImageNameW`<br>- 对端 PID：`iphlpapi.GetExtendedTcpTable(AF_INET, TCP_TABLE_OWNER_PID_CONNECTIONS)`（Loopback TCP）或 `GetNamedPipeClientProcessId`（Named Pipe） | 匹配 `HARNESS_NAMES` 时需剥离 `.exe` 后缀并忽略大小写（如 `codex.exe` → `codex`）。<br>**`proc_cwd(pid)` 权衡**：Windows 无公开只读他进程 CWD API（读 PEB 需 `PROCESS_VM_READ` + 未公开偏移 + WOW64 适配且受 PPL/权限限制），故 Windows 上 `proc_cwd` 采用 best-effort（无法读取时返回 `None`），`resolve_caller` 优先使用显式 `sessionLabel` |
| **12** | **Daemon IPC、文件锁与后台进程派生**<br>`cli.py:20,49,149-195`; `cua_runtime.py:3942-4018`; `mac_engine.py:22,368-397` | `AF_UNIX` (`/tmp/fmu-runtime.sock`, `/tmp/fmu-ax.sock`) + `fcntl.flock` + `Popen(..., start_new_session=True, close_fds=True)` | **`RuntimeIPC`**：`127.0.0.1` loopback TCP + `%LOCALAPPDATA%\fmu\`（或 `FMU_HOME`）会话发现 JSON `{port, pid, token}` 与每连接/请求鉴权 token<br>**`FileLock`**：`kernel32.LockFileEx(LOCKFILE_EXCLUSIVE_LOCK \| LOCKFILE_FAIL_IMMEDIATELY)`<br>**后台派生**：`creationflags = DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` | **避坑 `msvcrt.locking`**：`msvcrt.locking(LK_NBLCK)` 在锁冲突时 CRT 内部会重试并阻塞约 **1 秒**，无法瞬间非阻塞返回；`LockFileEx` 可在毫秒级立即返回 `ERROR_LOCK_VIOLATION (33)`。选择 loopback TCP 规避 Windows `AF_UNIX` 缺失 `LOCAL_PEERPID` 及路径/权限兼容性问题 |
| **13** | **临时路径、浏览器路径、下载安全与遥测脱敏**<br>`browser_engine.py:474,3889,3905,4511,5003,5210`; `telemetry.py:39` | `/tmp/fmu-*`、`~/Library/...`、`/Applications/Google Chrome.app/...`、POSIX 路径正则 `/(?:Users\|private\|var\|tmp)/...` | **`tempfile.gettempdir()`** + **`BrowserPaths`**：<br>- Playwright：`%LOCALAPPDATA%\ms-playwright\chromium_headless_shell-*\chrome-headless-shell-win64\chrome-headless-shell.exe`<br>- Chrome/Edge：注册表 `App Paths` + `Program Files` / `Program Files (x86)` / `%LOCALAPPDATA%` + `User Data\Default\Preferences`<br>- `sanitize_download_filename` 过滤非法字符与保留设备名<br>- `telemetry.py` 扩展盘符/UNC 正则 | `sanitize_download_filename` 必须剥离 `<>:"/\|?*` 并在主干名（忽略大小写及后续扩展名，如 `CON.txt`、`NUL.tar.gz`）命中 Windows 保留设备名 `CON, PRN, AUX, NUL, COM1-9, LPT1-9` 时添加安全前缀（如 `_`）；`telemetry.py` `_PATH_TOKEN_RE` 需新增 `(?:[A-Za-z]:\\|\\\\)[^\s"';)]+` |
| **14** | **MenuBar 状态栏与 LiveView HUD**<br>`fmu_ax.swift:2073-4533`; `mac_engine.py:118-233` | `NSStatusBar.system.statusItem` + 无焦点 `NSPanel` (`FMUHudPanel`) 实时缩略图与高亮框 | **`StatusNotifier` 抽象接口**：macOS 保留现有 MenuBar/HUD；Windows 首期实现为无焦点状态追踪/结构化日志（可选 Win32 托盘 `Shell_NotifyIconW`） | `stop` / `resume` 核心中断门控不依赖 GUI HUD，而是由跨平台 `get_stop_file()`（`Path(tempfile.gettempdir()) / "fmu-stop.json"` 或 `FMU_STOP_FILE`）统一驱动，确保 `fmu --stop` / `fmu --resume` / `fmu --status` 在双平台行为一致 |

---

## 3. 无法 1:1 映射的明确边界（Explicit Non-1:1 Boundaries）

以下 8 项机制在 macOS 与 Windows 之间**不存在 1:1 对等实现**，设计上必须明确其边界原因、系统行为与错误处理策略：

### 3.1 Continuity / iPhone Mirroring (`com.apple.ScreenContinuity`)
- **macOS 机制**：`fmu_ax.swift:1660-1863` 为 `com.apple.ScreenContinuity` / `"iphone mirroring"` 实现专属 `ContinuityHIDSession`，短暂激活窗口并 warp 物理光标执行 `.cghidEventTap` 投递后恢复现场。
- **Windows 边界**：Windows 不存在 Apple Continuity / iPhone Mirroring 协议（Windows Phone Link 为独立配对软件，不具备统一的系统级镜像窗口自动化接口）。
- **处理策略**：列为 **macOS 专属能力（Not Supported on Windows）**；Windows 后端绝不效仿该临时前台特例。

### 3.2 私有跨 Space SPI (`_AXUIElementCreateWithRemoteToken`) vs `EnumWindows` + `DWMWA_CLOAKED`
- **macOS 机制**：`fmu_ax.swift:1179-1214` 使用未公开私有符号 `@_silgen_name("_AXUIElementCreateWithRemoteToken")` 构造 20 字节 token 枚举 `id = 1..1499` 以抓取非当前 Space 的窗口。
- **Windows 边界**：Win32 `EnumWindows` 与 UIA Root 原生枚举所有虚拟桌面（Virtual Desktops）的顶级 `HWND`，无需私有符号探测；但其他虚拟桌面窗口与挂起 UWP 应用的 `IsWindowVisible(hwnd)` 仍返回 `True`。
- **处理策略**：Windows 枚举窗口必须额外调用 `dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED=14)`，精准区分“当前桌面被遮挡窗口（`cloaked == 0`，可交互/可截屏）”与“系统隐藏/挂起窗口（`cloaked != 0`，如 `DWM_CLOAKED_SHELL=2`）”。跨虚拟桌面归属查询可通过 `IVirtualDesktopManager` 只读检查，不做抢焦点切换虚拟桌面。

### 3.3 `NSStatusBar` / `NSPanel` Live View HUD vs `StatusNotifier` 降级边界
- **macOS 机制**：`fmu_ax.swift:2073-4533` 在 Swift 守护进程内嵌 `NSApplication`、菜单栏常驻图标及无焦点 `NSPanel` 实时缩略图与绿色边框高亮。
- **Windows 边界**：Windows 无 Swift `NSStatusBar` / `NSPanel` 对应物，且后台 Python 进程无需维持完整的悬浮 PiP 渲染窗口。
- **处理策略**：通过 `StatusNotifier` 抽象隔离；`notify_status()` / `available()` 在 Windows 首期提供轻量化无焦点状态存储/托盘通知或安全 no-op，`--live-view` 在 `StatusNotifier.available() == False` 时返回清晰的结构化状态说明而不破坏主流程；`--stop` / `--resume` / `--status` 通过跨平台 Stop JSON 文件保持 100% 一致。

### 3.4 Windows UIPI / UAC 提权窗口隔离
- **系统机制**：Windows 用户界面特权隔离（UIPI）禁止中/低完整性级别（Standard User）进程向高完整性级别（Administrator / UAC 提权，如管理员 PowerShell、任务管理器、服务管理器）窗口发送 `SendMessageTimeoutW` / `PostMessageW` 或执行部分 UIA 控制操作。
- **边界限制**：除非可执行文件位于受信任路径（`\Program Files\`）、具备有效代码签名并在 Manifest 声明 `uiAccess="true"`，否则操作系统返回 `ERROR_ACCESS_DENIED (5)`；标准 Python 解释器默认不具备 `uiAccess`。
- **处理策略**：捕获权限拒绝（`ACCESS_DENIED` / `E_ACCESSDENIED`）后立即返回明确错误（提示目标窗口为高权限 UAC 提权窗口，当前进程权限受 UIPI 隔离），**严禁**弹窗提权或绕过。

### 3.5 最小化窗口 (`IsIconic(hwnd) == True`) 的 `PrintWindow` 截屏边界
- **系统机制**：Windows DWM 在窗口被其他窗口**遮挡（occluded）**时仍持续合成其表面，因此 `PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)` 可无焦点完整截屏；但一旦窗口处于**最小化状态（`IsIconic(hwnd) == True`）**，DWM 会停止合成实时表面，导致 `PrintWindow` 返回失败或全黑/仅标题栏缩略图。
- **处理策略**：截屏前必须校验 `IsIconic(hwnd)`；若为 `True`，**显式报错**（说明目标窗口处于最小化状态，后台截屏需要窗口处于非最小化状态，哪怕被其他窗口遮挡），**严禁**调用 `ShowWindow(SW_RESTORE)` 还原窗口抢占焦点。

### 3.6 不支持后台 Pattern 的现代自绘控件
- **系统机制**：部分现代 WinUI 3 / DirectX / 游戏 / 自绘 Canvas / 未暴露可写 Pattern 的自定义控件既无 `InvokePattern`/`ValuePattern` 等可操作接口，又不响应经典 Win32 `BM_CLICK`/`WM_SETTEXT`（如直接依赖焦点与物理输入的 `Chrome_RenderWidgetHostHWND` 或自定义绘制面板）。
- **处理策略**：**严格抛出 `UnsupportedBackgroundControlError`**，附带控件 `ControlType`、`ClassName`、已支持 Pattern 列表与建议（如网页应使用 `surface="web"`），**严禁**回退到 `SetForegroundWindow`、`SetCursorPos`、`SendInput` 或通用 `WM_KEYDOWN`/`WM_CHAR`。

### 3.7 `launchctl asuser`、`pkill` & `swiftc` 按需编译 vs Windows 零编译纯 Python 架构
- **macOS 机制**：`mac_engine.py:235-374` 在运行时检查并调用 `swiftc -O` 编译 `fmu_ax.swift`，并通过 `/bin/launchctl asuser <uid>` 在图形用户会话下启动 `fmu-ax`，同时在 `mac_engine.py:362,493` 通过 `pkill -f "fmu-ax --daemon ..."` 清理旧/未授权（TCC）守护进程。
- **Windows 边界**：Windows 无需安装 MSVC / Swift 编译器；Windows 后端采用纯 Python 标准库 `ctypes`（`user32`, `gdi32`, `kernel32`, `iphlpapi`, `dwmapi`）+ `comtypes`（动态绑定系统自带 `UIAutomationCore.dll`）实现零编译运行，进程默认即在当前交互式桌面会话运行，无需类似 `launchctl asuser` 的会话跳转（但在 Windows Service Session 0 下不可访问交互式桌面，属运行上下文限制）；守护进程独占与失效清理通过 `LockFileEx` 锁与进程 PID/句柄生命周期管理实现，无需 `pkill`。

### 3.8 `windows-latest` Server Runner 固有限制归类预案（R5 预留）
GitHub Actions `windows-latest` 当前为 **Windows Server 2025（OS 10.0.26100）** 非交互式云服务器镜像，存在以下客观环境约束：
1. **无物理多显示器拓扑**：仅单虚拟显示适配器，跨屏坐标与多屏 DPI 切换无法真实覆写。
2. **默认 100% 缩放（96 DPI）**：Per-Monitor DPI v2 真实高缩放（125%/150%/200%）需真机桌面验证。
3. **非交互 UAC 提权环境**：无法在 CI 中交互式点击 UAC 同意框验证 UIPI 跨权限场景。
4. **OCR FOD 语言包受限**：M1 探针在 `windows-latest`（Server 2025）上实测 `AvailableRecognizerLanguages = [en-US]`，但非英语语言包（如 `zh-Hans` / `ja-JP`）及未预装 FOD 的 Windows Server 镜像仍可能缺少对应 OCR 语言包。

> **验收纪律**：上述 4 项在 M4 验收报告中必须单独归类为**“待真机人工验证项”**，不得通过伪造 mock 或静默 `skip`/`xfail` 混入核心 CI 通过项；核心 CI 测试中对于 OCR 缺失语言包等预期边界应验证后端返回明确的结构化能力边界提示而非崩溃。

---

## 4. 跨平台抽象层架构（`src/fmu/platform/`）

### 4.1 架构原则与包目录布局

禁止在 `cli.py`、`cua_runtime.py`、`browser_engine.py`、`telemetry.py` 中散落平台判断分支；所有平台差异收敛于 `src/fmu/platform/`，由单点工厂 `get_platform_backend()` 根据 `sys.platform` 一次性装配注入。

```text
src/fmu/
├── __init__.py
├── cli.py                   # 仅依赖 platform 工厂注入的 RuntimeIPC / FileLock / DesktopBackend / StatusNotifier
├── cua_runtime.py           # 平台无关编排；FasterMacUseRuntime.mac 指向 DesktopBackend 兼容别名
├── browser_engine.py        # 平台无关浏览器驱动；通过 BrowserPaths / OcrBackend / StatusNotifier 解耦
├── guard.py                 # 50Hz IntrusionGuard 通用逻辑；采样委托 IntrusionProbe
├── sessions.py              # CallerIdentity / SessionRegistry 通用逻辑；进程查询委托 ProcessInspector
├── stop_control.py          # 跨平台 Stop/Resume 控制（由原 mac_engine.py 剥离）
├── mac_engine.py            # 薄兼容垫片（保留 MacNativeEngine 与旧导出符号，委托 platform/macos）
├── prefs.py / replay.py / setup_cmd.py / telemetry.py
└── platform/
    ├── __init__.py          # PlatformBackendBundle + get_platform_backend() 单点工厂
    ├── base.py              # UnsupportedBackgroundControlError + 8 个 Protocol 接口契约
    ├── macos/               # M2 从现有 macOS 实现迁移
    │   ├── __init__.py
    │   ├── desktop.py       # MacNativeEngine -> DesktopBackend
    │   ├── ipc.py           # UnixSocketIPC (AF_UNIX) + FlockFileLock (fcntl.flock)
    │   ├── guard.py         # CoreGraphics + lsappinfo -> IntrusionProbe
    │   ├── process.py       # libproc.dylib + LOCAL_PEERPID -> ProcessInspector
    │   ├── paths.py         # macOS Chrome / Playwright / sanitize_download_filename -> BrowserPaths
    │   ├── ocr.py           # Vision OCR via fmu-ax -> OcrBackend
    │   └── status.py        # NSStatusBar / LiveView HUD -> StatusNotifier
    └── windows/             # M3 新增原生 Windows 实现
        ├── __init__.py
        ├── com_thread.py    # 专用 COINIT_MULTITHREADED 无窗 COM MTA 线程与命令队列
        ├── uia_backend.py   # DesktopBackend (UIA CacheRequest + Patterns + EventHandlers + 安全 Win32 消息)
        ├── screenshot.py    # PrintWindow(PW_RENDERFULLCONTENT) + DPI v2 + IsIconic/DWMWA_CLOAKED
        ├── ipc.py           # LoopbackTcpIPC (127.0.0.1 + token) + LockFileExFileLock
        ├── guard.py         # GetCursorPos / GetForegroundWindow / GetLastInputInfo (32-bit wrap)
        ├── process.py       # CreateToolhelp32Snapshot + QueryFullProcessImageNameW + GetExtendedTcpTable
        ├── paths.py         # Chrome/Edge/Playwright Windows 路径 + 保留设备名清理 -> BrowserPaths
        ├── ocr.py           # Windows.Media.Ocr (WinRT) + FOD 能力边界 -> OcrBackend
        └── status.py        # Windows StatusNotifier (轻量状态/托盘适配)
```

### 4.2 抽象接口契约（与 `PROJECT.md § Interface Contracts` 1:1 一致）

```python
# src/fmu/platform/base.py
from __future__ import annotations
from pathlib import Path
import threading
from typing import Any, Callable, Protocol


class UnsupportedBackgroundControlError(RuntimeError):
    """Raised when a native control does not support background UIA patterns or safe background window messages."""


class DesktopBackend(Protocol):
    bounds_agents: set[str]
    def execute(self, req: dict[str, Any]) -> str: ...
    def reset(self, bounds_agents: set[str] | None = None) -> None: ...
    def shutdown(self) -> None: ...


class RuntimeIPC(Protocol):
    def is_daemon_running(self) -> bool: ...
    def request(self, payload: dict[str, Any], timeout: float = ...) -> dict[str, Any]: ...
    def serve(self, handler: Callable[[dict[str, Any], int | None], dict[str, Any]], stop_event: threading.Event) -> None: ...


class FileLock(Protocol):
    def acquire(self, timeout: float = ...) -> bool: ...
    def release(self) -> None: ...


class IntrusionProbe(Protocol):
    def cursor_position(self) -> tuple[float, float] | None: ...
    def seconds_since_last_physical_input(self) -> float | None: ...
    def frontmost_app_identity(self) -> str | None: ...  # bundle/window/process identifier


class ProcessInspector(Protocol):
    def resolve_peer_pid(self, conn: Any) -> int | None: ...
    def proc_info(self, pid: int) -> tuple[int, int, str, float] | None: ...  # (pid, ppid, name, start_time)
    def proc_cwd(self, pid: int) -> str | None: ...


class OcrBackend(Protocol):
    def recognize_image(self, image_path: str, *, clip: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...


class BrowserPaths(Protocol):
    def find_playwright_headless_shell(self) -> str | None: ...
    def find_browser_executable(self, browser: str = "chrome") -> str | None: ...
    def find_browser_preferences(self, browser: str = "chrome") -> Path | None: ...
    def sanitize_download_filename(self, name: str) -> str: ...


class StatusNotifier(Protocol):
    def notify_status(self, state: str, detail: dict[str, Any] | None = None) -> None: ...
    def available(self) -> bool: ...
```

### 4.3 `get_platform_backend()` 单点工厂与兼容性策略

- `src/fmu/platform/__init__.py` 暴露 `PlatformBackend` 数据容器（聚合上述 8 个接口实例及锁工厂）与 `get_platform_backend()`（基于 `@lru_cache` / 单例缓存，按 `sys.platform == "darwin"` / `sys.platform == "win32"` 延迟导入对应子包）。
- **导入安全性（Zero Import-Time Side Effects）**：`fmu.guard` 与 `fmu.sessions` 不再在模块顶层直接 `ctypes.CDLL("/usr/lib/libproc.dylib")` 或 `ctypes.CDLL(".../CoreGraphics")`，而是仅在实际实例化或调用时通过 `get_platform_backend()` 解析。
- **`mac_engine.py` 兼容垫片**：保留 `src/fmu/mac_engine.py` 导入路径与 `MacNativeEngine`、`USER_STOPPED_ERROR`、`is_user_stopped`、`interruptible_sleep` 等符号，内部转发至 `fmu.stop_control` 与 `fmu.platform.macos.desktop`（仅在 macOS 或显式调用时激活原生层），保障上游调用与已有测试 100% 兼容。

---

## 5. Windows UIA COM 线程模型与缓存细节

### 5.1 专用无窗 COM MTA 线程（`com_thread.py`）

根据 Microsoft Learn *UI Automation Threading Issues* 规范：
1. **严格禁止在拥有 UI 窗口的 STA 线程同步调用跨进程 UIA**，否则跨套间消息回传与阻塞等待将引发死锁或界面卡死。
2. **专用线程隔离**：Windows 后端在后台创建单线程/线程池工作线程 `fmu-win-uia`（不创建任何 HWND 或消息泵），在该线程生命周期入口调用 `ole32.CoInitializeEx(None, COINIT_MULTITHREADED /* 0x0 */)`，退出时调用 `ole32.CoUninitialize()`；同时在首次导入 `comtypes` 前设置 `sys.coinit_flags = 0` 防止主线程隐式按 STA 初始化引发 `RPC_E_CHANGED_MODE (0x80010106)`。
3. **跨线程队列派发**：所有来自 `DesktopBackend.execute(req)` 的树采集、Pattern 执行与事件读取均通过线程安全的 `queue.Queue` + `concurrent.futures.Future` 派发至该 MTA 线程串行/超时执行，避免 COM 接口指针跨套间裸传导致 `RPC_E_WRONG_THREAD`。

### 5.2 `IUIAutomationCacheRequest` 批量预取与避坑规则

1. **一次跨进程预取**：使用 `IUIAutomation.CreateCacheRequest()` + `FindAllBuildCache` / `TreeWalker.GetFirstChildElementBuildCache` / `GetNextSiblingElementBuildCache` 一次取回子树属性，禁止对每个节点逐个 RPC 访问 `Current*` 属性（消除 N+1 跨进程往返延迟）。
2. **`AddPattern` 必须配合 `AddProperty`**：调用 `cache_req.AddPattern(UIA_ValuePatternId)` **不会**自动缓存 `Value.Value` 属性，必须显式调用 `cache_req.AddProperty(UIA_ValueValuePropertyId)` 等对应属性 ID；否则读取 `CachedValue` 将失败或取不到最新值。
3. **`TreeScope` 限制**：`TreeScope_Ancestors` 不可用于 `FindAllBuildCache` 或 `CacheRequest.TreeScope`；采集窗口子树统一使用 `TreeScope_Element | TreeScope_Children`（配合有界递归深度与交互角色裁剪，对齐 macOS 树规模预算）。
4. **COM 释放与超时防护**：单步操作设置显式超时，防止目标应用无响应挂死 MTA 线程；针对 `SendMessageTimeoutW` 降级必须携带 `SMTO_ABORTIFHUNG | SMTO_BLOCK`（如 1500ms 超时）。

---

## 6. 浏览器双通道策略与 `pyproject.toml` 依赖拆分方案

### 6.1 浏览器双通道策略（Playwright/CDP + Chrome/Edge MV3 扩展）

| 通道 | 适用场景 | Windows 适配策略 | 零焦点 / 并发保障 |
|---|---|---|---|
| **Channel A: Headless / CDP (`mode="headless"`)** | 公开网页、无需现有登录态的高并发任务 | `BrowserPaths.find_playwright_headless_shell()` 定位 `%LOCALAPPDATA%\ms-playwright\chromium_headless_shell-*\chrome-headless-shell-win64\chrome-headless-shell.exe`，回退探测已安装 `chrome.exe` / `msedge.exe`；启动参数保留 `--disable-background-timer-throttling`、`--disable-backgrounding-occluded-windows`、`--disable-renderer-backgrounding` | 完全无头后台运行，不创建可见窗口、不触碰用户桌面焦点与光标 |
| **Channel B: MV3 扩展桥接 (`mode="chrome"` / `"extension"`)** | 已登录 Chrome / Edge 会话 | **100% 复用现有 `extension/manifest.json` 与 `extension/background.js`**：出站连接 `ws://127.0.0.1:19222/ext`；`background.js:1236-1265` 的 `isMacHost()` 已根据平台自动把 `cmdorctrl` 映射为 Windows `Control`，`chrome.tabs`/`chrome.debugger`/`chrome.downloads` API 在 Chrome 与 Edge 上原生通用 | 通过 `chrome.tabs.create({active: false})` 与 `'Agent'` Tab Group 在后台隔离运行；`downloads.onDeterminingFilename` 结合 `sanitize_download_filename` 静默拦截下载，不触发 Save As 弹窗抢焦点 |

### 6.2 `pyproject.toml` PEP 508 跨平台依赖拆分方案

保持 `name = "faster-mac-use"`、`requires-python = ">=3.10"` 与 `fmu = "fmu.cli:main"` 不变，后续在 Milestone 2 按 PEP 508 环境标记（Environment Markers）精准拆分平台专属依赖，保证 **macOS 零新增第三方原生包、Windows 无需系统编译器即可干净安装**：

```toml
dependencies = [
  "playwright>=1.40.0",
  "comtypes>=1.4.0; sys_platform == 'win32'",
  "pillow>=10.0.0; sys_platform == 'win32'",
]
```

- **通用依赖**：`playwright>=1.40.0`（macOS 与 Windows 均有官方预编译 wheel）。
- **Windows (`sys_platform == 'win32'`) 专属依赖**：
  - `comtypes>=1.4.0`：纯 Python COM 客户端，动态绑定系统自带 `UIAutomationCore.dll`，无 C/C++ 编译依赖。
  - `pillow>=10.0.0`（或纯 stdlib `zlib`/`struct` PNG 编码，若需零额外依赖可在 M3 评估是否省去 `pillow`）：用于高效压缩 `PrintWindow` GDI 位图及裁剪 `clip` 图像。
  - Win32 系统 API（`user32`, `gdi32`, `kernel32`, `iphlpapi`, `dwmapi`, `advapi32`）全部通过标准库 `ctypes` 调用，不引入重型 `pywin32`。
  - WinRT OCR：M3 可按需评估轻量 `winrt-Windows.Media.Ocr` / `winrt-Windows.Graphics.Imaging`（`sys_platform == 'win32'`）或 PowerShell WinRT 桥接，并严格遵循第 3.8 节能力边界契约。
- **macOS (`sys_platform == 'darwin'`)**：保持零额外第三方依赖（继续由系统级 `swiftc` + 原生框架支撑 `fmu_ax.swift`），确保上游 PR 对 macOS 用户无任何额外安装负担。
