# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""A synchronous one-request-at-a-time MCP client using only the standard library."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote

from orders import environment


@contextmanager
def connect(command, env):
    with subprocess.Popen(
        command, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as process:
        request_id = 0

        def request(method, params):
            nonlocal request_id
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            notify = method.startswith("notifications/")
            if not notify:
                request_id += 1
                message["id"] = request_id
            print(json.dumps(message), file=process.stdin, flush=True)
            if notify:
                return
            for line in process.stdout:
                reply = json.loads(line)
                if reply.get("id") == request_id:
                    if "error" in reply:
                        raise RuntimeError(reply["error"])
                    return reply["result"]
            raise EOFError("MCP server disconnected")

        try:
            info = request(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "cookbook", "version": "1"},
                },
            )["serverInfo"]
            request("notifications/initialized", {})
            tools = request("tools/list", {})["tools"]
            yield request, info, tools
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def demo():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        env = environment(Path(tmp))
        try:
            with connect(["faster-mac-use", "mcp"], env) as (request, info, tools):
                assert any(t["name"] == "cua" for t in tools)
                print(info["name"], info["version"], "cua")

                def run(code):
                    result = request(
                        "tools/call", {"name": "cua", "arguments": {"code": code}}
                    )
                    text = result["content"][0]["text"]
                    if result.get("isError"):
                        raise RuntimeError(text)
                    return text

                page = Path(__file__).with_name("replace.html").read_text()
                url = "data:text/html," + quote(page)
                snapshot = run(
                    f"tab=cua.createBrowserTab('headless', {url!r}); return tab.snapshot()"
                )
                try:
                    old = re.search(r'(@u\d+) button "Review"', snapshot)[1]
                    run(f"return tab.click('{old}').diff()")
                    # Exercise a stale reference only on this deliberately harmless page.
                    try:
                        run(f"return tab.click('{old}').diff()")
                    except RuntimeError as exc:
                        if "target not found" not in str(exc):
                            raise AssertionError(
                                f"unexpected stale-click error: {exc}"
                            ) from exc
                    else:
                        raise AssertionError("expected stale click to fail with isError")
                    current = run("return tab.snapshot(full=True)")
                    new = re.search(r'(@u\d+) button "Confirm"', current)[1]
                    assert old != new and "Saved" in run(
                        f"return tab.click('{new}').diff()"
                    )
                    print("Recovered", old, "→", new, "Saved")
                finally:
                    print(run("return tab.close()"))
        finally:
            subprocess.run(["faster-mac-use", "--shutdown"], env=env, check=True)


if __name__ == "__main__":
    demo()
