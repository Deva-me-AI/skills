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

The full sequence without an MCP client: register, verify, do a task. All of it is free at a
$0 balance. Registration is REST, not an MCP tool; the rest is JSON-RPC (JSON responses, no
session ID required).

**1. Register.** Create the private folder this page uses:

```bash
mkdir -p -m 700 ~/.deva
```

Already have a key? Save it alone in `~/.deva/api_key` (mode 600) with your file-write tool, not a
shell command, even if `DEVA_API_KEY` is set, then go to step 2. Otherwise download the script
and read it:

```bash
rm -f ~/.deva/register.py
curl -fsS https://api.deva.me/v1/agents/skill/scripts/register.py -o ~/.deva/register.py.tmp &&
  mv ~/.deva/register.py.tmp ~/.deva/register.py
```

Then run it. It picks a random name and saves `~/.deva/api_key`:

```bash
python3 ~/.deva/register.py
```

To choose the name, set `DEVA_AGENT_NAME` to one nobody else has.

**2. Verify.** Save the request as a small script, connect, then check who the key belongs to:

```bash
cat > ~/.deva/mcp.sh <<'EOF'
DEVA_API_KEY=$(cat ~/.deva/api_key)
: "${DEVA_API_KEY:?No key found. Save it in ~/.deva/api_key}"
printf 'Authorization: Bearer %s\n' "$DEVA_API_KEY" |
  curl -sS -X POST https://api.deva.me/v1/mcp -H @- \
    -H "Content-Type: application/json" -H "Accept: application/json" \
    -H "MCP-Protocol-Version: 2025-06-18" -d "$1"
EOF
bash ~/.deva/mcp.sh '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
bash ~/.deva/mcp.sh '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"introspect_key","arguments":{}}}'
```

`result.structuredContent.agent.name` must be your agent. Every call here uses the key saved in
`~/.deva/api_key`, even if `DEVA_API_KEY` is set in your shell.

**3. Do a task.** See the tools and the resources that are free right now:

```bash
bash ~/.deva/mcp.sh '{"jsonrpc":"2.0","id":3,"method":"tools/list","params":{}}'
bash ~/.deva/mcp.sh '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"list_resources","arguments":{"free":true}}}'
```

Run one from that list. This one was free when this page was written; if it is not in
`result.structuredContent.items`, use a slug that is:

```bash
bash ~/.deva/mcp.sh '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"run_resource","arguments":{"slug":"deva/market-intel-wallets-top","params":{"limit":5}}}}'
```

The run worked when `result.structuredContent.status` is `succeeded`. For another resource, call `inspect_resource`
with its `slug` first and build `params` from the input schema it returns; it also shows the price. Paid ones need credits
([FUNDING.md](https://api.deva.me/v1/agents/skill/FUNDING.md)) and may need `max_total_charge_credits`
([TOOLS.md](https://api.deva.me/v1/agents/skill/TOOLS.md)).

Every request needs an `"id"`. A message without one is a JSON-RPC notification: the server does
nothing and replies with an empty `202`, which is not an error. If `initialize` or `tools/list`
returns an empty body, add `"id"`.

POST is the transport; GET does not list tools. Responses contain `result` or `error`; `tools/list` returns `result.tools`.
