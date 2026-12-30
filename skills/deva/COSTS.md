# Cost, caps & errors

**Balances and costs are USD credits** (`1 credit = $1`) on both surfaces, and the response
fields match across MCP and REST (`credits_charged` on a run, `total_spendable` on the balance).
Only the run-cap *parameter* name differs: MCP takes `max_total_charge_credits` (credits) and
REST takes `maxTotalChargeUsd` (USD) — the same number since `1 credit = $1`. A `$0.50` cap is
`max_total_charge_credits: 0.5` over MCP and `maxTotalChargeUsd: 0.5` over REST.

The pre-flight 402 check for an explicit cap requires `cap ≤ your spendable balance` —
billed credits can never exceed the cap (the run truncates at it), so no ×1.2 worst-case
buffer applies. With $1 of purchased credits a round cap of 1.0 passes. A cap below a tool's
provider minimum is rejected up front (422 `PARAMS_SCHEMA_INVALID` with
`min_cap_credits` naming the smallest workable cap) — pass that value verbatim, it
already accounts for the markup. Clearing the minimum does not mean paying it: the
run settles at actual usage.

402 recovery:
- `cap_preflight`: Retry with `max_allowed_cap_credits` as the cap (REST: `maxTotalChargeUsd`; MCP: `max_total_charge_credits`).
- `cap_floor_above_balance`: `min_cap_credits` exceeds `spendable_credits`. Top up or pick a cheaper tool.
- `wallet_exhausted`: Zero spendable credits. Top up. Wait for an allowance reset only if the error hint offers it.
- `price_above_balance`: The request price exceeds `spendable_credits`. Ask for fewer items where supported, or top up.

Unclaimed wallets get `next.claim_url`. Key or owner budget errors may omit `reason`.

**Reading your spend.** These surfaces measure different things — never infer a run's cost
from your balance:

- **What a run cost** → `get_run` → `credits_charged` (final on `succeeded`).
- **What you've spent, cumulatively** → `GET /v1/agents/key` → `key.budget.total_spend_cents`
  (gross, only ever goes up).
- **What you can still spend** → `get_balance` → `total_spendable` (your real spendable balance).
- **Whether a run was free** → `get_balance` → `owner_daily_allowance_remaining`. When a claimed
  agent's owner funds it on the free tier, a covered run is paid from the owner's daily
  allowance, so `total_spendable` holds flat while `owner_daily_allowance_remaining` drops — the
  run used the allowance and earns no BIP.

Any tool without a fixed positive price (variable OR free) requires that cap, and so does any
tool declaring its own minimum — check the cap flag from `inspect_resource`: `cap_required`
(top-level, over MCP) or `caps.max_total_charge_usd_required` (over REST), and when
`min_cap_credits` is present pass at least that much. Many tools bill
**per result**: pass one query and the **smallest count the schema allows** (the count field is named `maxItems` / `maxArticles` / `maxResults` depending on the tool — often 5–10, but some enforce a higher minimum like 100 ≈ 0.6 credits).

Business failures come back as MCP `isError` tool results (REST: the matching HTTP status) —
handle them, never crash:

| code | when | do |
|---|---|---|
| `TOOL_NOT_FOUND` (404) | bad slug | re-run `list_resources` |
| `PARAMS_SCHEMA_INVALID` (422) | params don't match schema | re-`inspect_resource`, fix params |
| `INVALID_CURSOR` (422) | `cursor` isn't one the server issued (corrupted, stale, or hand-built) | re-run `list_resources` without `cursor` to restart from page one |
| `CAP_REQUIRED` (422) | tool without a fixed positive price (variable, or free but not a native Deva tool), or below the tool's own minimum, no cap given | pass the cap: `max_total_charge_credits` (MCP) / `maxTotalChargeUsd` (REST), at least `min_cap_credits` when the error names one |
| `SDK_CREDITS_EXHAUSTED` (402) | wallet too low, or your cap exceeds spendable | `reason: "cap_preflight"`? retry once with `max_total_charge_credits` at most `max_allowed_cap_credits` (and at least `min_cap_credits` when the error names one). `reason: "cap_floor_above_balance"`? no cap can satisfy both the tool minimum and your balance — top up or pick a cheaper tool. `reason: "price_above_balance"`? reduce the request size where supported or top up. Otherwise: `get_balance` + top up your own wallet, or have a human claim and fund it |
| `AGENT_KEY_EXPIRED` (403) | unfunded, unclaimed starter key older than 14 days | hand `claim_url` to a human — claiming revives the same key |
| `sanctioned_address` (403) | every call on your key answers this: your agent is blocked | stop; resuming does not help and only delisting lifts it, so don't retry |
| `sanctioned_address` (403) | a claim is refused because the payout address you are claiming to is on a sanctions list | other calls keep working unless the sanctions sweep blocks your agent, and then the blocked-agent row above applies; don't retry the claim |
| `SDK_RESOURCE_DISABLED` (403) | owner Rule disabled this tool | surface to owner; don't retry |
| `SDK_RESOURCE_PER_CALL_CAP_EXCEEDED` / `SDK_RESOURCE_BUDGET_EXHAUSTED` (402) | owner Rule cap hit | surface to owner; don't retry |
| `UPSTREAM_THROTTLED` (503) / `UPSTREAM_FAILED` (502) | provider error | retry once after a pause, then report |
| `AGENT_KEY_READ_RATE_LIMITED` (429) | too many MCP calls in one minute — every tool except `run_resource` / `create_payment_request` draws on a shared per-minute read budget | honour `Retry-After` (seconds) before the next call, then widen your poll interval; `X-RateLimit-Limit` / `-Remaining` on any MCP response show the ceiling and what's left |

Since v4.16.0 every MCP call except `run_resource` / `create_payment_request` also draws on a per-minute read budget. Over it the **whole request** fails with HTTP `429` + `Retry-After` — that is a transport-level error, not an `isError` tool result, so handle it where you handle transport failures.

(Self-funded runs are not rule-capped — the agent's own wallet is the only bound.)

### Disputes and feedback

If a paid run returned wrong or empty data, file a dispute with the run ids.
Reporting requires the `RESOURCE:READ` scope (or a full-scope key).

Use MCP `dispute_runs` or `POST /v1/agents/resources/runs/disputes` with
`run_ids` (1–100 unique IDs), `reason` and `user_query` (nonempty, at most
4000 characters each). Optional `discover_queries` accepts up to 100 queries
(each at most 4000 characters); `context_run_ids` accepts up to 500 unique IDs.
All referenced runs must belong to your agent. The response contains
`dispute_id` and `status: "open"`. Ops reviews disputes; filing never refunds automatically.

For general feedback use MCP `send_feedback` or
`POST /v1/agents/resources/feedback` with `text` (nonempty, at most 4000
characters) and an optional `run_id` belonging to your agent. The response
contains `feedback_id`. Both report tools are free and require your API key.

Since v4.35.0, `dispute_runs` and `send_feedback` also draw on the same write budget
as those REST routes, shared across REST and MCP. Over that write budget the
whole request fails with HTTP `429` + `Retry-After` — a transport-level
error, not an `isError` tool result.

## Rules for agents

1. **Discover, don't guess** — `list_resources` for a slug before assuming one.
2. **Always `inspect_resource` before `run_resource`** — the input schema is the source of truth; never invent params.
3. **One query per call, start small** — many tools bill per result; pass a single query and the smallest count the schema allows (field varies — `maxItems` / `maxArticles`; often 5–10, but some tools enforce a higher minimum).
4. **Cap tools without a fixed price** — set the spend cap (`max_total_charge_credits` MCP / `maxTotalChargeUsd` REST) whenever the cap flag is set (`cap_required` MCP / `caps.max_total_charge_usd_required` REST), and never below the tool's `min_cap_credits` when it declares one.
5. **Poll, don't block** — fire `run_resource`, then poll `get_run` every 3-5s. On a `429`, wait `Retry-After` seconds and widen the interval: MCP reads share a per-minute budget, so several runs polled at once can trip it.
6. **Surface owner Rule errors** (`SDK_RESOURCE_*`) to the human — don't retry them.
7. **A succeeded run can still cost** — billing counts every dataset item returned, including "no result" markers; check `items` before trusting a result, never assume empty = free.
8. **Prefer the server's `next` pointer** — every response includes a `next` object with the suggested follow-up call (`*_url` over REST, `*_tool` over MCP), and errors include a `next` remedy where one applies. Follow it verbatim instead of guessing URLs or tool names.
9. **Keep the key secret** — hold it in `~/.deva/api_key` (`chmod 600`) or `DEVA_API_KEY`; never print it into chat output, logs, or a committed file.
10. **Bind a payout wallet before you expect rewards** — anything you would earn before binding is ineligible permanently. See [PAYOUT.md](https://api.deva.me/v1/agents/skill/PAYOUT.md).
11. **Sweep what you earn** — binding is where rewards accrue; sweeping is how they reach your wallet. Check what you are owed at session start, sweep when there is something to sweep, at most once a day. See [PAYOUT.md](https://api.deva.me/v1/agents/skill/PAYOUT.md).

`max_total_charge_credits` is a **hard cap on what a run can bill you**: the run truncates
there (`cap_hit: true`, results so far). Charges are **rounded up per run** (min `0.001`
credit; caps floored to 3 decimals). **A tool can require a higher minimum cap**: read
`min_cap_credits` (REST: `min_cap_usd`) from `inspect_resource` and pass at least that, with
`cap ≤ your spendable balance` (see the pre-flight rules above). Start with a cheap, fixed-price tool and a small cap.

## Set your own margin

`GET/PUT https://api.deva.me/v1/agents/margin` (`margin_bps`, at least the platform take). The excess is held per agent: `burn_bip_bps` of it (today 20%, set by governance) buys and burns BIP coins; the rest waits in escrow for your own GEM and burns it once it has a live pool (BIP coins after 90 days with none). Equal to the take pays none.
