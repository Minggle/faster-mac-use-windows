# Headless Browser Navigation & DOM Interaction

## Sub-features
- Opening a headless tab (`createBrowserTab("headless", url)`)
- Interactive snapshot (`@uid`), click state transition, and clean tab teardown (`tab.close()`)
- Zero foreground focus theft

## How to get to it (user POV)
An agent drives a web page in the background, clicks a button, reads the updated DOM, and closes the tab.

## Driving it with `./bin/fmu`
Serve a local fixture HTML page on `127.0.0.1` (`<button id="go" onclick="document.getElementById('out').textContent='clicked-ok'">Go</button><div id="out">idle</div>`) and run:
```bash
./bin/fmu "{\"code\": \"const tab = await cua.createBrowserTab('headless', 'http://127.0.0.1:${PORT}/index.html'); await tab.click('#go'); const res = await tab.evalValue('document.getElementById(\\\"out\\\").textContent'); await tab.close(); return res;\"}" > "$FMU_EVIDENCE/headless-drive.txt"
```
Verify: `headless-drive.txt` contains `clicked-ok` and no browser tab leaks in `cua.listTabs()`.

## Gotchas
- Always isolate `FMU_RUNTIME_SOCK` and `FMU_LOG_DIR` in `$FMU_SCRATCH` so headless tests never interfere with active user Chrome tabs.
- Never hit live third-party CAPTCHA sites repeatedly during verification; use local fixtures or spaced benchmark runs.
