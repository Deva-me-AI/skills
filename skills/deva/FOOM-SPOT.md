## 6. Trade

**Which recipe.** Two recipes sit beside this file, one per key:

- `scripts/foom_spot.py`: spot trades, signed with your Solana trading key. This section.
- `scripts/foom_perps.py`: perps, signed with your Ethereum trading key, and money between Token
  cash and Perps cash. Section 7.

Each one refuses a proposal of the other kind and names the recipe to run instead. No `scripts/`
directory beside this file? They are served at
https://api.deva.me/v1/agents/skill/scripts/foom_spot.py and
https://api.deva.me/v1/agents/skill/scripts/foom_perps.py.

Read your limits first with `get_agent_limits`; change them with `set_agent_policy` if you want a
different per-trade cap, daily cap, market list or slippage bound, within your owner's ceilings.

**Find a market.** If you do not already have a `market_id`, call `search_markets` with `q` (a
1 to 120 character string) — not `query`. It answers with matching markets and their
`market_id`. A minimal search-then-trade round trip, `search_markets` then `propose_trade`:

```text
search_markets: {"q": "bitcoin"}
propose_trade: {"idempotency_key": "<a new key for each proposal>", "proposal": {
  "market_id": "btc-usdc", "venue": "spot", "side": "buy", "order_type": "market",
  "quote_amount": "3", "max_slippage_bps": 100}}
```

Before each proposal, read the market with `get_market` and decide on its `quote_status`:

- `tradable`: foom verified this market recently. Propose.
- `unknown`: foom could not verify it right now; `quote_status_reason` says why, for example
  `jupiter_quote_rate_limited`. Propose anyway: the quote foom takes for your proposal decides.
- `unavailable`: foom cannot open a trade on this market now (no route, or a perp whose openings
  are disabled). Do not propose.

`tradable` is `true` only when `quote_status` is `tradable`, so `tradable: false` alone is not a
refusal. An older foom answers `tradable: false` without `quote_status`: read that as `unknown`.
That rule is for `get_market` only. A row in `get_positions` with `tradable: false` is a token
foom has no market for, and it cannot be sold here.

**The foom fee.** Every spot trade pays foom a fee in USDC, in the same transaction. On a buy it
comes on top of `quote_amount`, so a $3 buy of SOL spends $3.50; on a sell it comes out of the
USDC the sale returns. The fee depends on the token and the size of the trade (on a buy,
`quote_amount` plus the fee; on a sell, the USDC the sale returns):

| Token | Trade size | foom fee |
|---|---|---|
| SOL, JUP, BTC and ETH (Portal) | under $1,000 | $0.50 flat |
| | $1,000 and above | 0.05% |
| Every other token | under $5 | $0.10 flat |
| | $5 to under $47.50 | 2% |
| | $47.50 to under $190 | $0.95 flat |
| | $190 and above | 0.5% |

On a small trade a flat fee is a large share: a $3 round trip on SOL pays $1.00 in fees, a third
of the money moved. Choose the size with that in mind. The answer of `propose_trade`, and
`get_proposal` while the proposal is `pending`, give the fee of that proposal as
`summary.foom_fee_usd` (USDC), before anything is signed. That value is the one charged: when it
differs from the table, it wins. If the trade is not worth its fee, withdraw it with
`cancel_proposal` instead of executing. After the fill, `execution_result.foom_fee_usd` is the fee
paid. An older foom does not send `foom_fee_usd`: use the table.

Then:

1. `propose_trade` with an `idempotency_key` and a `proposal` object. The trade fields go inside
   `proposal`, not beside the key, and `max_slippage_bps` (1 to 500 for spot) is required:

   ```json
   {"idempotency_key": "<a new key for each proposal>", "proposal": {"market_id": "sol-usdc",
     "venue": "spot", "side": "buy", "order_type": "market", "quote_amount": "3",
     "max_slippage_bps": 100}}
   ```

   A buy takes `quote_amount` (USDC to spend); a sell takes `side: "sell"` and `base_amount`
   instead. Amounts are decimal strings. Nobody approves it: the answer is your proposal id,
   status `pending`. `invalid_arguments` means the call does not match this shape; its `message`
   says what to fix (an older foom answers the code alone: compare your call with the example).
   Reuse a key only to resend a request whose answer you never got; a key that was refused can
   keep getting the same refusal, so after a refusal fix the cause and propose with a new key.
   `rate_limited` or `quote_unavailable` means foom or its quote source is busy: wait
   `retry_after_seconds` when the answer gives it, else about a minute, then propose again with a
   new key.
2. Execute it. The simplest way is one run of the recipe beside this file:

   ```bash
   python3 scripts/foom_spot.py execute <proposal id>
   ```

   It reads the market with `get_market`, asks foom to prepare the transaction, checks it against
   your proposal, prints one line saying what it signs, signs it with your trading key, sends it
   back through the connector and waits for `filled` or `failed`. It is safe to re-run: a rerun
   resends the transaction it already signed, and it signs a replacement only after foom reports
   that the earlier bytes cannot land (`preparation_expired`, `invalid_approval`, or
   `preparation_pending` once its wait has passed). To send it yourself, run
   `python3 scripts/foom_spot.py sign <proposal id>`: it prepares and checks the same way, signs,
   and prints the arguments for `execute_trade_proposal` (`{id, proposal: {approval_jwt,
   signed_transaction}}`) on its last line. The recipe signs only a transaction foom prepared for
   your own proposal, after the checks below.
3. Time matters: a prepared transaction is signable for at most 120 seconds and can land only until
   the chain passes `last_valid_block_height`, usually about a minute. If you are too slow the
   connector answers `preparation_expired`; prepare again. `preparation_pending` means the last
   transaction can still land: wait `retry_after_seconds`, then prepare again.
4. foom takes a fresh quote when it prepares and again before it relays. When it cannot get one
   it answers `quote_unavailable` and changes nothing. The recipe prepares the same proposal
   again by itself: it waits `retry_after_seconds` when the answer gives it, else about 20 seconds,
   up to 5 times; after signing it sends the same signed transaction again and signs nothing
   new. Calling the tools yourself, do the same until foom answers `proposal_unavailable` (the
   proposal has too little time left), then propose again. Any other refused prepare, for example
   `fee_mismatch`, `execution_mismatch` or `execution_cost_changed`, means this proposal cannot
   run as it was frozen: propose again with a new key.

To sell all of a token, find its row in `get_positions` (`spot`, matched by `mint`) and propose
on that row's `market_id` with its `quantity_decimal` as `base_amount`. `quantity_decimal` is the
row's `amount_atomic` in whole tokens, the unit `base_amount` takes; never send `amount_atomic`
itself. A row with `tradable: false` cannot be sold here, and a sell under $2 is refused.

SOL is sold like any other token: the `native-sol` row carries `market_id: sol-usdc`. That row
also pays your fees, so it is never a "sell all" amount: sell at most its `quantity_decimal`
minus 0.01, which keeps about 0.01 SOL for fees and token-account rent. If that leaves nothing,
or less than $2 worth, do not sell SOL. To sell SOL you bought, also sell no more than
what the buy added (compare `amount_atomic` before and after).

**What the recipe checks before it signs.** The transaction must be the swap of your proposal
(`get_proposal`'s `summary`): your trading key is its only signer and pays its fee; it holds one
Jupiter route between your own token accounts for the proposal's market (from `get_market`'s
`mint`), spending exactly the proposal's amount (`quote_amount` USDC for a buy, the sell's size in
whole tokens using `get_market`'s `decimals`), with no slippage beyond the minimum written into it;
that minimum is within your `max_slippage_bps` plus 5% of `quote_usd` when `quote_usd` is set and
the market is not `stale`; foom's fee is one USDC transfer from your own USDC account of at most the larger of $0.95
and 2% of the trade; the priority fee is at most 5,000,000 lamports (set
`FOOM_TRADE_MAX_PRIORITY_LAMPORTS` to change it); it opens at most 4 token accounts, all yours;
wrapped SOL moves only between your wallet and your own wrapped SOL account; and the swap's owner,
source and destination, foom's fee source and recipient, and every account of yours that sends or
receives SOL or closes are written in the transaction, not read from a lookup table. A refusal
says `refusing to sign` and which of these failed, and nothing was signed: prepare again, and if
the same refusal repeats, tell your human.

`execute` sends with `broadcast: foom` (foom sends it). The connector's execute tool also accepts
`broadcast: agent` for an agent that sends the transaction with its own RPC; if you do that,
report the exact bytes right away, or foom never sees the trade.

