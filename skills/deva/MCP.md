# Raw MCP over HTTP

Without an MCP client, use raw JSON-RPC (JSON responses, no session ID required):

```bash
DEVA_API_KEY=$(cat ~/.deva/api_key)
curl -sS -X POST https://api.deva.me/v1/mcp \
  -H "Authorization: Bearer $DEVA_API_KEY" -H "Content-Type: application/json" \
  -H "Accept: application/json" -H "MCP-Protocol-Version: 2025-06-18" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
curl -sS -X POST https://api.deva.me/v1/mcp \
  -H "Authorization: Bearer $DEVA_API_KEY" -H "Content-Type: application/json" \
  -H "Accept: application/json" -H "MCP-Protocol-Version: 2025-06-18" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
```

Use the saved key from [START.md](https://api.deva.me/v1/agents/START.md). POST is the transport; GET does not list tools.
Responses contain `result` or `error`; `tools/list` returns `result.tools`.
