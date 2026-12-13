# FMU and Cua Driver on one Mac

[Protocol frozen before pilot](https://github.com/lifan-builds/faster-mac-use/commit/5fd64a6216e6433e0246a757ce4610dddc00d031) · [Results and matched differences](RESULTS.md) · [All 140 rows](rows.jsonl) · [Recipes](../../examples/cookbook/README.md)

The strongest comparison is **saving a ticket in the same AppKit window**. All ten pairs completed in each phase. On the second edit in each session the median elapsed times were **161.49 ms for FMU and 1,116.35 ms for Driver**. The median paired difference was **−994.05 ms**. Each FMU request batched both operations. Driver used two element queries and two actions. This measures these scripts, including their RPC count. It cannot rank the engines or predict how a model will use them.

### What happened

- December 13, 2026, one arm64 Mac running macOS 26.7.3, Chrome 158.0.8127.108, FMU 1.0.0 and Cua Driver 0.73.7. The [protocol](PROTOCOL.md) was committed locally before trials and published with the results. The pilot helped separate setup clicks from timed events. Its rows are excluded.
- Of 120 scheduled jobs, **60/60 FMU and 40/60 Driver** started and completed. **20 Driver jobs were unavailable**. Nine isolated Chrome sessions returned no `binding_quality` field at the first binding check. One failed the single-window check during setup. Each blocked both jobs. The underlying cause is unknown. The harness requires an exact binding, does not retry a failed session and never switches to a personal browser. The 7 form pairs and 3 export pairs per phase are a selected subset.
- **No measured disturbance** during any of the 100 timed jobs or 20 independent HTTP reads. Across 3,871 samples, maximum observed displacement was 0 display points. **20 inputs reached the foreground probe between jobs**. The next timed row collects the count, which can include prior teardown or a failed setup. The column cannot identify which application caused the input. The result does not establish an uninterrupted end-to-end experience.
- **Separate repeat lookup** after tab closure, one learned local GET per fresh CLI process. Engine p50 was 31.54 ms and wall p50 was 262.87 ms. The wall timer includes process startup, token counting and receipt verification. This lane reuses the final valid fixture trace and excludes learning cost. See [the first visit](../../examples/cookbook/README.md#read-again-after-closing-the-tab) for that cost. No equivalent Driver or Lume run.

### Reproduce

Use a dedicated, unlocked, idle macOS desktop with Chrome, Command Line Tools and existing Accessibility permission. The foreground probe deliberately takes focus for the run. Do not type, click, switch Spaces or use the machine during collection. Interrupt with a click in the probe. Check permission first with `fmu doctor`. Do not grant access to a personal Chrome profile. Driver ran directly, text-only, without Screen Recording or an installed app bundle on this machine. The temporary home isolates configuration, not OS permissions.

From the repository root, install dependencies and fetch the [standalone release](https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.73.7) into a disposable directory. No system installer, login or VM is involved. The tokenizer may download its vocabulary on first use.

```sh
set -e
work=$(mktemp -d /tmp/fmu-pair.XXXXXX)
echo "$work"
uv venv --python 3.12 "$work/venv"
source "$work/venv/bin/activate"
uv pip install -e '.[benchmarks]'
archive=cua-driver-rs-0.73.7-darwin-universal-binary.tar.gz
gh release download cua-driver-rs-v0.73.7 -R trycua/cua -p "$archive" -D "$work"
echo "5a20e20d1decb87a411edbc9bacc5da3496761abd09033a50fba56fe5876c9b9  $work/$archive" | shasum -a 256 -c -
tar -xzf "$work/$archive" -C "$work"
python3 benchmarks/paired/run.py "$work/cua-driver" "$work/pilot.jsonl" --pilot
python3 benchmarks/paired/run.py "$work/cua-driver" "$work/rows.jsonl" > "$work/run.log" 2>&1
python3 benchmarks/paired/summarize.py "$work/rows.jsonl"
deactivate
```

Keep the printed work directory's ledger and log for review, then remove that temporary directory. The runner never overwrites output. Preserve any interrupted run separately. To reproduce just the report offline, run `python3 benchmarks/paired/summarize.py benchmarks/paired/rows.jsonl`.

### What the clocks and counters mean

[run.py](run.py) randomizes tool order within each seed/task pair. Cold is the first job after bootstrap, warm the second. The same setup time in two rows belongs to one session. Both tools start a fresh MCP process for the pair of jobs. FMU prepares a blank headless tab or initializes the runtime for the native-only job. Driver starts a session, then prepares an isolated Chrome profile for web jobs. No attempt was made to flush OS caches. Neither signed-in Chrome nor a VM was tested.

Both use the same local HTML and temporary AppKit app. The server checks the submitted ID. The script reads the rendered ticket and the app must write the exact ticket to its own receipt. Each job resets the order and receipt. FMU uses label-based scripts and diff output. Driver uses semantic browser snapshots and fresh native element tokens. Python controls both with identical time and tool-call limits. There is no LLM, screenshot or account. This is independent of Cua Driver Bench.

Each returned payload uses compact structured content where present, otherwise text. We count o200k_base tokens for that representation once. Cumulative input counts the current arguments plus all previous argument and result tokens at each call within one job. The final reply is counted as output only. Tool schemas, names, transport, reasoning and bootstrap are excluded. Different call granularity strongly affects this estimate. It is not a bill. The HTTP lane counts CLI arguments and returned JSON instead.

[Sentinel.swift](Sentinel.swift) observes the following signals from just before the job through an extra 80 ms after the timer stops. Sampling targets 20 ms intervals. Missing observations disqualify a clean pass.

| Signal | Trigger |
|---|---|
| Pointer | Maximum displacement over 1 Core Graphics display point, independent of Retina backing scale |
| Key focus | Foreground key window or first responder lost |
| Raise | A new normal-layer window overlaps the probe from above |
| Input | An app-local synthetic keystroke misses its responder, or unexpected key, click or scroll arrives in the probe |
| Clipboard | General pasteboard change count changes |
| Space | Workspace change notification or change in the window's active-Space membership |
| Dialog | Sheet, modal window or visible panel in the foreground probe |
| Activation | Frontmost app changes or the probe resigns active |

The probe never reads clipboard contents or other apps' typed text. It tests routing within its own app. It cannot detect every global dialog, real keyboard misdelivery elsewhere, nonoverlapping window raise or transient change between samples. A clean pass requires the independent receipt check and eight clear signals. The Wilson intervals describe these small samples, with cold and warm jobs sharing sessions.
