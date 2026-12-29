# `faster-mac-use` (`npx` launcher)

MIT-licensed thin launcher for [Faster Mac Use (`fmu`)](https://github.com/lifan-builds/faster-mac-use) on macOS.

[![fmu drives Chrome and native macOS in the background: zero tabs, zero focus steals](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/fmu-zero-tab-cli.webp)](https://github.com/lifan-builds/faster-mac-use)

**[⭐ Star on GitHub](https://github.com/lifan-builds/faster-mac-use)** if `fmu` saves you a focus steal.

```sh
npx -y faster-mac-use mcp
npx -y faster-mac-use doctor
npx -y faster-mac-use opencli hackernews top --limit 5
```

Delegates to an installed `fmu` binary on `PATH`, or falls back to `uvx faster-mac-use <args...>`. The core `faster-mac-use` runtime launched by this wrapper is licensed under `AGPL-3.0-only`.

[![10-second Agent Autofill demo](https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/docs/assets/agent-autofill-demo-10s.gif)](https://github.com/lifan-builds/agent-autofill)

**[Star Faster Mac Use on GitHub](https://github.com/lifan-builds/faster-mac-use)** · Pair it with **[Agent Autofill](https://github.com/lifan-builds/agent-autofill)** for review-first form filling and one-time login handoffs.
