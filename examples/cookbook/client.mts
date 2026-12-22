// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import { strict as assert } from "node:assert";
import { spawn, execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";

const dir = mkdtempSync(join(tmpdir(), "fmu-mcp-"));
const homeDir = join(dir, "home");
mkdirSync(homeDir, { recursive: true });
const env = { ...process.env, FMU_HOME: homeDir, FMU_TAB_LEDGER: join(homeDir, "agent-tabs.json"),
  FMU_RUNTIME_SOCK: join(dir, "f.sock"), FMU_LOG_DIR: dir,
  FMU_MENUBAR: "0", FMU_BRIDGE_PORT: "0", FMU_NO_AUTO_UPDATE: "1", FMU_NO_UPDATE_CHECK: "1" };
const server = spawn("faster-mac-use", ["mcp"], { env, stdio: ["pipe", "pipe", "inherit"] });
const closed = once(server, "close");
const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
let id = 0;

async function request(method: string, params: object) {
  const notify = method.startsWith("notifications/");
  server.stdin.write(JSON.stringify({ jsonrpc: "2.0", method, params, id: notify ? undefined : ++id }) + "\n");
  if (notify) return;
  while (true) {
    const line = await lines.next();
    if (line.done) throw Error("MCP server disconnected");
    const message = JSON.parse(line.value);
    if (message.id !== id) continue;
    if (message.error) throw Error(message.error.message);
    return message.result;
  }
}

async function run(code: string, expectError = false): Promise<string> {
  const result = await request("tools/call", { name: "cua", arguments: { code } });
  const text = result.content[0].text;
  if (expectError) {
    assert.equal(result.isError, true, `Expected isError=true, got: ${text}`);
    return text;
  }
  if (result.isError) throw Error(text);
  return text;
}

try {
  const { serverInfo } = await request("initialize", {
    protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "cookbook", version: "1" }
  });
  await request("notifications/initialized", {});
  const { tools } = await request("tools/list", {});
  assert(tools.some((t: { name: string }) => t.name === "cua"));
  console.log(serverInfo.name, serverInfo.version, "cua");
  const html = readFileSync(new URL("./replace.html", import.meta.url), "utf8");
  const url = JSON.stringify("data:text/html," + encodeURIComponent(html));
  const snapshot = await run(`tab=cua.createBrowserTab('headless', ${url}); return tab.snapshot()`);
  try {
    const old = snapshot.match(/(@u\d+) button "Review"/)![1];
    await run(`return tab.click('${old}').diff()`);
    // Only provoke this error on the synthetic, side-effect-free page.
    assert.match(await run(`return tab.click('${old}').diff()`, true), /target not found/);
    const current = await run("return tab.snapshot(full=True)");
    const next = current.match(/(@u\d+) button "Confirm"/)![1];
    assert.notEqual(old, next);
    assert.match(await run(`return tab.click('${next}').diff()`), /Saved/);
    console.log("Recovered", old, "→", next, "Saved");
  } finally {
    console.log(await run("return tab.close()"));
  }
} finally {
  server.stdin.end();
  await closed;
  execFileSync("faster-mac-use", ["--shutdown"], { env });
  rmSync(dir, { recursive: true, force: true });
}
