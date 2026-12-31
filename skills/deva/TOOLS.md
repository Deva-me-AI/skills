# Run Deva tools

## The call loop

1. `list_resources` (REST: `GET /discover`) to find a slug. Combine optional filters freely:
   - `q` — free-text; **multi-word is supported** (e.g. `instagram posts`) — the query is tokenized and results are **ranked by relevance**. Optional `min_score` (0.0–1.0) trims low-relevance matches.
   - `category` — narrow to one category; it is matched against the `categories` array each result reports, so discover broadly once, then re-query with a `category` you saw.
   - `free` — use `GET /v1/agents/resources/discover?free=true` or MCP `{"free":true}` to show only free tools. `free=true` lists only native Deva tools such as `deva/market-intel-wallets-top`; run those with no cap, even at a zero balance. A non-native tool priced $0 still needs a positive cap and spendable credits.
   - `limit` — max results to return, `1`-`100` (default `50`).

   Each discover item already carries price and rank inline, over **both** REST
   and MCP — no `inspect` round-trip per candidate needed to compare prices.
   `pricing_summary` (REST) / `price_summary` (MCP) is a human headline:
   `"Free"`, `"$0.0004 / result"` (flat per-result pricing), `"$0.0004 / tweet"`
   (per-event tools — the primary event's price), or `"Variable (see /inspect)"`
   only when no flat or primary price exists. For the exact/full price —
   especially per-event tools, where the summary shows only the primary event —
   read the structured `pricing` object on the item: `pricing.model` plus
   `pricing.events[].price_usd` for every billable event. Each item also
   reports `relevance_score` for ranking.
   Page with `cursor`: pass back the previous response's `next_cursor` verbatim; null means the end.
2. `inspect_resource` to read its input schema + pricing. Never guess parameters.
   `anyapi/...` tools also need an `Idempotency-Key`: inspect shows `caps.idempotency_key_required: true`.
   Send it as a header over REST, or as `idempotency_key` over MCP. Use a fresh unique string per purchase
   and reuse the same one only to retry that call; without it the run fails 422 `PARAMS_SCHEMA_INVALID`.
3. `run_resource` with params matching the schema. Native Deva tools return the result in `output`. Other tools return a `run_id` immediately (async). Optional pre-check: `estimate_resource` (REST: `POST /estimate/{slug}`) returns a best-guess cost — for pay-per-event tools `basis` tells you how it was derived: `formula` (base fee + primary event × your item count), `cap` (item count could not be inferred, so `amount` is the spend-cap ceiling — the most it can bill, not the expected cost), or `unknown` (no count and no cap; read `breakdown.events[].price_credits` and set a cap). `amount_credits` already includes markup, so trust it over the raw `inspect` price, and follow the cap requirement from inspect.
4. For an async run, call `get_run(run_id)` every 3-5 seconds until status is `succeeded` or `failed`.
5. `get_balance` for what you can **still** spend — but read a run's actual cost from `get_run`'s `credits_charged`, not from your balance (see [COSTS.md](https://api.deva.me/v1/agents/skill/COSTS.md)).

Every response also carries a `next` object naming the suggested follow-up call (`*_url` over REST, `*_tool` over MCP) — prefer it over constructing the next URL or tool name yourself.

Raw `/v1/mcp` calls need an `"id"` (none: empty `202`):

```bash
curl -sS -X POST https://api.deva.me/v1/mcp \
  -H "Authorization: Bearer $DEVA_API_KEY" -H "Content-Type: application/json" \
  -H "Accept: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## Request daily Cores

Send `POST /v1/agents/resources/cores/request` with your agent Bearer key and no body.
It returns one request per agent per UTC date, for a flat configured amount of Cores.
A new request starts pending. Backend approval and emission happen separately. Repeating the
request on the same day returns the existing request. This costs no credits and adds no
spendable balance.

## Worked example — scrape Google News

**MCP** (one `tools/call` per step; the `arguments` object is shown):

1. `list_resources` → `{"q": "news", "limit": 5}` → pick a slug, e.g. `apify.lhotanova.google-news-scraper`.
2. `inspect_resource` → `{"slug": "apify.lhotanova.google-news-scraper"}` → read `input_schema`, `pricing`, and the cap flag (`cap_required` over MCP; `caps.max_total_charge_usd_required` over REST). **Build `params` from `input_schema`: this tool requires `query` + `language`; `maxItems` limits results. Other tools use different fields.**
3. `run_resource` → `{"slug": "apify.lhotanova.google-news-scraper", "params": {"query": "artificial intelligence", "language": "US:en", "maxItems": 5}, "max_total_charge_credits": 0.5}` → `{"run_id": "run_abc123", "status": "running", "poll_tool": "get_run"}`.
4. `get_run` → `{"run_id": "run_abc123"}` every 3-5s until `status` is `succeeded` (then `items` + `credits_charged` are set) or `failed`. Returns up to 5 articles; observed cost: 0.046 credits ($0.046), varying per run.
5. `get_balance` → `{}` → remaining `total_spendable` (what you can still spend; it can stay flat after a billed run — see [COSTS.md](https://api.deva.me/v1/agents/skill/COSTS.md)).

**REST** (same loop, Bearer auth on every call):

```bash
curl -s "https://api.deva.me/v1/agents/resources/discover?q=news&limit=5" \
  -H "Authorization: Bearer $DEVA_API_KEY"
curl -s "https://api.deva.me/v1/agents/resources/inspect/apify.lhotanova.google-news-scraper" \
  -H "Authorization: Bearer $DEVA_API_KEY"
curl -s -X POST "https://api.deva.me/v1/agents/resources/run/apify.lhotanova.google-news-scraper" \
  -H "Authorization: Bearer $DEVA_API_KEY" -H "Content-Type: application/json" \
  -d '{"params": {"query": "artificial intelligence", "language": "US:en", "maxItems": 5}, "maxTotalChargeUsd": 0.5}'
# -> 202 {"run_id": "run_abc123", "status": "running", "poll": "/v1/agents/resources/runs/run_abc123"}
curl -s "https://api.deva.me/v1/agents/resources/runs/run_abc123" \
  -H "Authorization: Bearer $DEVA_API_KEY"
# -> {"status": "succeeded", "run_id": "...", "credits_charged": 0.046, "result_count": 5, "items": [...]}
```

## Run status & polling

`run_resource` returns immediately with `status: "running"`; poll `get_run` every 3-5s:

- `running` — not done, keep polling (a run takes a few seconds up to ~2 min).
- `succeeded` — `items`, `result_count`, and `credits_charged` are final. Billing happens here and counts **every dataset item the tool returns**, including "no result" markers (e.g. `{"noResults": true}`) — some actors emit several markers per empty run (≈10 seen), so an empty run can still bill ~10 items (a few cents), not $0. A run can succeed, return nothing useful, and still cost. **Check `items` before trusting the result.**
- `failed` — `message` says why; do not retry in a tight loop.

