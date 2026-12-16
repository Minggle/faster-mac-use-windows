# Background demo

The [16-second real-screen capture](assets/fmu-background.webp) shows a live 1×-speed macOS split-screen run on December 13, 2026: continuous foreground coding on the left while `fmu` drives signed-in Chrome (`"Agent"` tab group via MV3) and native macOS `Calculator.app` (`7 × 6 = 42`, `+ 8 = 50`) in the background on the right, closing its agent tab with `cua.closeMyTabs()`.

During the live native + Chrome capture, [`BackgroundIntrusionGuard`](../benchmarks/guard.py) sampled the physical pointer and frontmost application at 50 Hz across **1,260 samples** and verified **0.0 px cursor drift**, **0 focus changes**, and **0 probe failures**.

The [paired local CLI & zero-tab run](assets/fmu-zero-tab-cli.webp) also shows `fmu headlessify probe`, closing all Chrome tabs (`0 tabs open`), and running `fmu site` + `fmu opencli` (`171+` adapters) over FMU's existing MV3 extension.

Measured local fixture timings from the paired shell/site run:

| Command | Recorded result | Engine time | Shell wall time |
| --- | --- | ---: | ---: |
| `fmu open http://127.0.0.1:50724 --headless` | Orders page, three elements | 430.2 ms | 765.1 ms |
| `fmu snapshot -i` | Filter input and Review button | — | 58.6 ms |
| `fmu fill @u2 42` | Filter changed to 42 | 20.9 ms | 75.4 ms |
| `fmu click @u3` | Review changed to Ready | 50.3 ms | 101.8 ms |
| `fmu diff` | Unchanged, CRC `71b7bd09` | 2.0 ms | 52.2 ms |
| `fmu close` | Shell tab closed | — | 51.9 ms |
| `fmu site 127.0.0.1 orders --json` | HTTP 200, order 42 ready, zero tabs | 20.67 ms | 99.6 ms |

[BackgroundIntrusionGuard](../benchmarks/guard.py) sampled the physical pointer and frontmost application during the commands. At a target rate of 50 Hz, it recorded 44 samples, 0.0 px maximum drift, zero focus changes and zero failed focus probes.

The site command estimated eight tokens for the returned order data, excluding the CLI envelope. It used a previously learned read-only adapter for `GET /api/orders`. The [field sample](../README.md#compare-tools) measured 300.2 ms median over 146 HTTP reads and 375.0 ms over 93 extension fetches. Network, site and cache conditions affect those numbers.

For a repeatable local exercise, see the [shell test](../tests/test_onboarding.py) and the [site adapter test](../tests/test_headlessify.py). For native apps and combined workloads, see the [benchmark report](architecture_and_benchmarks.md).
