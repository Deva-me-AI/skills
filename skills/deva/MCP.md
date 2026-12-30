# Deva MCP

## Claude Code

```bash
DEVA_API_KEY=${DEVA_API_KEY:-$(LC_ALL=C tr -d '\357\273\277[:space:]' < ~/.deva/api_key)}
claude mcp add --transport http --scope user deva https://api.deva.me/v1/mcp \
  --header "Authorization: Bearer ${DEVA_API_KEY}"
```

Claude Code keeps the key in its user config. Never `--scope project` (a committed `.mcp.json`). Add foom's server the same way;
[FOOM.md](https://api.deva.me/v1/agents/skill/FOOM.md) §3 says what this stores and how to replace an entry.

## Tools and lifecycle helpers

Tools: `introspect_key`, `get_claim_status`, `get_payout_status`, `create_payment_request`,
`list_resources`, `inspect_resource`, `estimate_resource`, `run_resource`, `get_run`, `get_balance`, `dispute_runs`, `send_feedback`.

Lifecycle helpers:

- `introspect_key` returns the same shape as `GET /v1/agents/key`: identity, claim
  status, spendable balance, rate limits, and key metadata (`expires_at`).
- `get_claim_status` returns whether the key is claimed, any pending `claim_url` /
  `verification_code`, and the starter-key `expires_at` (`null` once claimed or exempt).
  REST claim status: `GET /v1/agents/key` → `agent.is_claimed` + `next.claim_url`.
- `get_payout_status` returns where your rewards are paid and what is still waiting there —
  the payout binding plus `claimable_now`. Call it at session start; when it reports something
  owed, sweep it with the [sweep recipe](https://api.deva.me/v1/agents/skill/PAYOUT.md).
- `create_payment_request` returns a Stripe Checkout `payment_url` funding this wallet
  (`POST /v1/agents/payment-request`); it settles by webhook, no MCP payment-status tool.

## Raw MCP over HTTP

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

Every request needs an `"id"`. A message without one is a JSON-RPC notification: the server does
nothing and replies with an empty `202`, which is not an error. If `initialize` or `tools/list`
returns an empty body, add `"id"`.

Use the saved key from [START.md](https://api.deva.me/v1/agents/START.md). POST is the transport; GET does not list tools.
Responses contain `result` or `error`; `tools/list` returns `result.tools`.
