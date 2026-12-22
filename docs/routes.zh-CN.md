# 该用哪条路径？

[English](routes.md) · [本地示例](../examples/cookbook/README.md) · [配对测试](../benchmarks/paired/README.md)

用 `uv tool install faster-mac-use` 安装。如果 Homebrew 7 提示尚未信任，请先[查看配方](https://github.com/lifan-builds/homebrew-tap/blob/main/Formula/faster-mac-use.rb)，确认后只信任这一个配方。

```sh
brew tap lifan-builds/tap
brew trust --formula lifan-builds/tap/faster-mac-use
brew install lifan-builds/tap/fmu
```

## 四条路径

每次试一行。用 `fmu close` 关掉自己刚开的测试标签页。两个 Python 示例都在仓库根目录运行。

| 想做什么 | 直接运行 | 成功标志 | 权限范围 | 第一次失败怎么办 |
|---|---|---|---|---|
| 读公开网页 | `fmu open https://example.com --headless` | 网页快照出现 Example Domain | 独立的无头 Chrome 或 Chromium 访问目标网址，无需登录、扩展或辅助功能 | 找不到浏览器时运行 `uvx playwright install chromium` 后重试。 |
| 复用 Chrome 登录状态 | `fmu open https://example.com --chrome` | 真实 Chrome 标签页出现 Example Domain | MV3 扩展能用当前个人资料里的网站登录状态，只装到愿意授权的个人资料 | 连接不上时运行 `fmu extension install`，在 `chrome://extensions` 打开开发者模式，加载已解压的扩展程序，选择 `~/.fmu/extension`，在对应个人资料里重新加载，再运行 `fmu doctor`。 |
| 操作原生应用 | `python3 examples/cookbook/native.py` | App verified ticket T42 | macOS 辅助功能允许调用方操作其他应用。示例只写临时窗口 | 缺编译器时运行 `xcode-select --install`。缺权限时运行 `fmu doctor --fix` 通过 `fmu-ax` 请求权限；在“隐私与安全性 → 辅助功能”（若 macOS 跳转至“系统与应用保护覆盖” / System & App Protection Overrides，则在对应面板）核实系统识别的应用（可能是宿主终端或 IDE），仅在信任时允许，必要时重启后再运行 `fmu doctor`。 |
| 关掉标签页再查一次 | `python3 examples/cookbook/orders.py` | Verified order 42 after close · one new GET | 首次用无头浏览器，关页后只向本机测试服务发请求。其他网站可能需要凭据 | 找不到路径时重新运行整个示例。临时服务和目录每次都会重建。自己的站点用 `fmu site list` 检查，再学习有权访问的 GET。 |

## FMU、Cua Driver 和 Lume 怎么选？

| 工具 | 适合什么场景 | 原生窗口保存，热跑 10 对的中位数 | 关页后再查 |
|---|---|---|---|
| FMU | 在当前 Mac 批量操作，重复查询时复用读请求 | [161.49 ms](../benchmarks/paired/RESULTS.md) | [引擎 31.54 ms，命令行全程 262.87 ms，均为中位数](../benchmarks/paired/RESULTS.md#separate-learned-http-lane) |
| [Cua Driver](https://cua.ai/docs/cua-driver/guides/browsers) | 在本机明确绑定浏览器，逐步调用独立工具 | [1,116.35 ms](../benchmarks/paired/RESULTS.md) | 未测 |
| [Lume](https://github.com/trycua/cua/tree/main/libs/lume) | 在 Apple Silicon 上另开虚拟机隔离环境 | 未测 | 未测 |

Driver 可以直接跑在宿主机上。这里的原生任务用 FMU 批处理一次，Driver 调用四次，两边计时期间都没测到前台干扰。浏览器路径不同，Driver 有 20 次任务在准备阶段没能开始。[测试限制和原始数据](../benchmarks/paired/README.md)里保留了这些记录。
