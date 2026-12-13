# Background demo

The [20-second replay](assets/fmu-background.webp) shows a local run on December 13, 2026, slowed down for reading. The left side shows excerpts from the CLI. The right side summarizes the whole run. The page and its JSON endpoint ran on the same Mac.

| Command | Recorded result | Engine time | Shell wall time |
| --- | --- | ---: | ---: |
| `fmu open http://127.0.0.1:50724 --headless` | Orders page, three elements | 430.2 ms | 765.1 ms |
| `fmu snapshot -i` | Filter input and Review button | — | 58.6 ms |
| `fmu fill @u2 42` | Filter changed to 42 | 20.9 ms | 75.4 ms |
| `fmu click @u3` | Review changed to Ready | 50.3 ms | 101.8 ms |
| `fmu diff` | Unchanged, CRC `71b7bd09` | 2.0 ms | 52.2 ms |
| `fmu close` | Shell tab closed | — | 51.9 ms |
| `fmu site 127.0.0.1 orders --json` | HTTP 200, order 42 ready, zero tabs | 20.67 ms | 99.6 ms |

[BackgroundIntrusionGuard](../src/fmu/guard.py) sampled the physical pointer and frontmost application during the commands. At a target rate of 50 Hz, it recorded 44 samples, 0.0 px maximum drift, zero focus changes and zero failed focus probes.

The site command estimated eight tokens for the returned order data, excluding the CLI envelope. It used a previously learned read-only adapter for `GET /api/orders`. The [field sample](../README.md#compare-tools) measured 300.2 ms median over 146 HTTP reads and 375.0 ms over 93 extension fetches. Network, site and cache conditions affect those numbers.

For a repeatable local exercise, see the [shell test](../tests/test_onboarding.py) and the [site adapter test](../tests/test_headlessify.py). For native apps and combined workloads, see the [benchmark report](architecture_and_benchmarks.md).
