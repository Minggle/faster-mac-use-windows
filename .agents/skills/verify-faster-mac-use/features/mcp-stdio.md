# MCP Stdio Handshake & `server/discover`

## Sub-features
- JSON-RPC `-32601` response to `server/discover` (prevents Antigravity startup hang)
- `initialize` returning `serverInfo`
- `tools/list` exposing `cua`

## How to get to it (user POV)
An MCP host starts `fmu mcp` over stdio, probes `server/discover`, initializes, and discovers the `cua` tool.

## Driving it with stdio JSON-RPC
```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":0,"method":"server/discover","params":{}}' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"verify","version":"1"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  | ./bin/fmu mcp > "$FMU_EVIDENCE/mcp-handshake.jsonl"
```
Verify: `id:0` has `"code": -32601`, `id:1` returns `"protocolVersion"`, and `id:2` lists tool `"cua"`.

## Gotchas
- Any stdout noise before JSON-RPC frames breaks MCP clients. Keep logs on stderr or `$FMU_LOG_DIR`.
