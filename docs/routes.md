# Choose a route

[中文](routes.zh-CN.md) · [Cookbook](../examples/cookbook/README.md) · [Paired test](../benchmarks/paired/README.md)

Install with `uv tool install faster-mac-use`. If Homebrew 7 refuses an untrusted formula, review [the formula](https://github.com/lifan-builds/homebrew-tap/blob/main/Formula/faster-mac-use.rb) before trusting just that formula.

```sh
brew tap lifan-builds/tap
brew trust --formula lifan-builds/tap/faster-mac-use
brew install lifan-builds/tap/fmu
```

## Route matrix

Run one row at a time. Use `fmu close` to close a test tab you opened. Run the two Python recipes from the repository root.

| Need | Try | Look for | Access you give | First failure and fix |
|---|---|---|---|---|
| Public or test page | `fmu open https://example.com --headless` | Example Domain in a web snapshot | Isolated Chrome or Chromium, network to the URL. No signed-in profile, extension or AX. | Browser missing? Run `uvx playwright install chromium` and retry. |
| Your signed-in Chrome | `fmu open https://example.com --chrome` | Example Domain in a real Chrome tab | The MV3 extension acts with this profile's website sessions. Use a profile you intend to share. | Bridge disconnected? Run `fmu extension install`. In `chrome://extensions` enable Developer mode, Load unpacked → `~/.fmu/extension`. Reload it in the intended profile, then run `fmu doctor`. |
| Native macOS AX | `python3 examples/cookbook/native.py` | App verified ticket T42 | macOS Accessibility lets the invoking tool control other apps. This recipe targets only a temporary test window. | Missing compiler? Run `xcode-select --install`. If AX is denied, run `fmu doctor --fix` to request access via `fmu-ax`; in Privacy & Security → Accessibility (or System & App Protection Overrides if macOS routes there), verify the app macOS identifies (possibly your terminal or IDE), allow it only if trusted, relaunch it if needed, then re-run `fmu doctor`. |
| Second lookup after tab closure | `python3 examples/cookbook/orders.py` | Verified order 42 after close · one new GET | First visit uses headless. After close, the learned read contacts only the loopback fixture. Other sites may need credentials. | Missing route? Run the whole example again. It creates a private site directory and server. For your own sites check `fmu site list` and relearn an authorized GET. |

## FMU, Cua Driver or Lume?

| Choose | When | Warm native Save p50, 10 pairs | Learned read after close |
|---|---|---|---|
| FMU | Batch work on your Mac, then reuse an observed read | [161.49 ms](../benchmarks/paired/RESULTS.md) | [31.54 ms engine, 262.87 ms CLI p50](../benchmarks/paired/RESULTS.md#separate-learned-http-lane) |
| [Cua Driver](https://cua.ai/docs/cua-driver/guides/browsers) | You want host tools with explicit browser binding and separate actions | [1,116.35 ms](../benchmarks/paired/RESULTS.md) | Untested |
| [Lume](https://github.com/trycua/cua/tree/main/libs/lume) | You need a separate guest OS on Apple Silicon | Untested | Untested |

Driver can run directly on the host. Lume provides a VM. The native script used one FMU batch versus four Driver calls. Neither disturbed the foreground during those attempts. Browser routes differed and 20 Driver jobs were unavailable at setup. Read the [limits and raw rows](../benchmarks/paired/README.md) before generalizing.
