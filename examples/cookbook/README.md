# Three local recipes

Run from a checkout on macOS with Python 3.10+, [uv](https://docs.astral.sh/uv/) and Chrome. Install the CLI with `uv tool install faster-mac-use`. The examples use synthetic data, temporary sockets and disposable tabs. The first install and first `uvx` resolution can need a network connection. See [route permissions and fixes](../../docs/routes.md).

## Read again after closing the tab

```sh
python3 examples/cookbook/orders.py
```

Look for `Ready T42`, `closed`, then `Verified order 42 after close · one new GET`. The script prints each actual command and wall time. It owns the server, port, trace and site directory for the entire sequence, so run it as a unit. The port disappears on exit.

1. [orders.py](orders.py) serves an order form on an ephemeral loopback port. It calls `fmu open <local-url> --headless` and reads the Filter ID from `fmu snapshot -i`.
2. `fmu fill @u1 42` uses that run's ID. `fmu click Review` posts the order. The page fetches the result and displays the ticket. If the click already returned the change, `fmu diff` reports `unchanged`.
3. `fmu close` must confirm closure. The fixture writes only the observed GET response and request metadata to a temporary trace. No POST, credentials or cookies are saved.
4. `fmu headlessify analyze <trace> --probe --save --allow-sensitive` probes the read and saves the learned route. Loopback requires explicit consent. Use this exception only with the generated test trace. A probe sends a real request.
5. `fmu site 127.0.0.1 orders --json` must return the same order over the HTTP tier. The server counts exactly one additional GET after probing. A stale copy cannot pass that check.

**Reset** by rerunning the command. Each invocation starts with no order or recipe and removes its temporary state on exit. The example shuts down its own daemon. No global site reset is needed.

One local FMU 1.0.0 run on macOS 26.7.3 took 1,500 ms wall to open, 119.8 ms to click, 51.3 ms to check the unchanged diff (2.5 ms engine), 173.5 ms to learn and 108.3 ms for the second lookup (21.57 ms engine). These are single observations. See [20 additional reads](../../benchmarks/paired/RESULTS.md#separate-learned-http-lane) for the distribution.

## Save a native receipt in one AX batch

```sh
python3 examples/cookbook/native.py
```

[The script](native.py) uses `swiftc` and macOS Accessibility. It launches a uniquely named [AppKit window](Orders.swift), fills Ticket and clicks Save in one request. The app writes its own receipt. Look for `App verified ticket T42`. The app exits and the directory disappears even on failure. CI checks the batch shape and exercises the Save action in-process without granting desktop access. Run this command locally to check AX itself.

## Recover a stale reference over MCP

```sh
python3 examples/cookbook/client.py
node --experimental-strip-types examples/cookbook/client.mts
```

Use Node 22.6+ for [TypeScript](client.mts). Both it and [Python](client.py) launch `uvx faster-mac-use mcp`, initialize stdio, discover `cua` and open [a tiny page](replace.html) that replaces Review with Confirm. The deliberate stale click is safe only on this synthetic page. Each client requests a fresh snapshot, resolves Confirm by name, checks for Saved, closes the tab and stdin, waits for the server and shuts down its private daemon. Look for `Recovered @u1 → @u2 Saved` and `closed`. IDs may vary. In a real workflow, verify whether the original action succeeded before repeating a write.

## Share a recipe

Copy this into a discussion or pull request. Keep personal data and saved sessions out of fixtures.

```md
### What I wanted to do
### Prerequisites and permissions
### Reproduce from a clean checkout
### Expected result and independent check
### Failure recovery and reset
### Tested environment and timings (include sample count)
```
