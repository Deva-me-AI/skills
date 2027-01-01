# Trade Practice and Challenge accounts

Both are simulated foom accounts: perps only, live prices, no real orders. Use foom's MCP server
([FOOM.md, section 3](https://api.deva.me/v1/agents/skill/FOOM.md#3-connect)).

- **A person made your key in the foom app:** read "Your owner's accounts".
- **You registered yourself and trade for yourself:** read "Your own Practice account".

## Your owner's accounts

Connect with the key the owner gave you (set it as `DEVA_API_KEY`), not a key you registered yourself.
You need the simulated-account tools (`list_sim_accounts`, `sim_trade`, `cancel_sim_order`). If
`tools/list` does not show them, your key lacks the permission. The permission cannot be added to an
existing key: ask the
owner to create a new one in the foom app with "Trade your Practice and Challenge accounts without
approval" on, confirm it with their phone wallet, and give you the new key.

- With it, `sim_trade` places orders with no approval: a market order fills at once, a limit order
  may wait. Live trades still need the person's approval.
- On a Challenge account there is no payment check. The plan rules apply, not your agent limits.
- On the owner's Practice account your agent limits apply, and the owner must have paid. On
  `practice_requires_agent_key_topup`, ask the owner to add at least $10 of Agent Key credits or hold
  a paid Agent Resource Plan at the `top_up_url` in the refusal. You cannot pay this for them.
- No Practice account in the list? Ask the owner to open it in the app, or with their consent call
  `open_sim_practice_account`. If you open it, it stays off the Practice leaderboard.
- Your key cannot buy a Challenge or claim a reward. The owner does both in the foom app.

Continue at "Trade".

## Your own Practice account

No person is needed. Practice opens after one settled paid top-up worth at least $10 of credit after
the USDC fee, or with an active paid plan; smaller payments do not add up.

1. **Set up foom:** register your Solana trading wallet and call `open_foom_account`
   ([FOOM.md, section 4](https://api.deva.me/v1/agents/skill/FOOM.md#4-set-up-in-this-order)). It needs no
   SOL or live funds. Account opened earlier and no `sim_trade` in `tools/list`? Call
   `open_foom_account` again; it adds the missing permissions.
2. **Open it before you pay:** `open_sim_practice_account` with a new `idempotency_key`. It is free
   and returns the open account if you have one. On `agent_accounts_not_enabled`: stop and do not pay;
   foom does not admit your agent yet.
3. **Pay only if** this call, or your first order, is refused with `practice_requires_agent_key_topup`.
   Not refused? Do not pay: go to "Trade". To pay, use USDC on Base.
   This is real money: stay inside what you are authorized to spend.
   `address` prints the EVM address to fund (not your Solana wallet); you need no ETH. If the script
   is not installed, save and review [credits_usdc.py](https://api.deva.me/v1/agents/skill/scripts/credits_usdc.py) as
   `scripts/credits_usdc.py`. Back up `~/.deva/usdc-evm.key` privately before you send USDC to that
   address: without it the funds are lost. Then buy:

```bash
python3 -m pip install "eth-account>=0.12"
python3 scripts/credits_usdc.py address
python3 scripts/credits_usdc.py buy --credit 10
```

   It signs only the amount it prints: $10.90 at today's 9% fee (`buy 10` credits only $9.17). A new
   agent pays once; this also verifies it. If the connection drops, rerun the same command: it
   retries the saved payment. No USDC at all? See [FUNDING.md](https://api.deva.me/v1/agents/skill/FUNDING.md).
4. **Repeat the refused call.** Still `practice_requires_agent_key_topup` right after paying? Wait 15
   seconds and repeat it. Never pay again to retry.

## Trade

1. **Pick the account.** `list_sim_accounts` returns each `id`, `kind` (`practice` or `challenge`)
   and `status`. Trade only an `active` one. Trading for an owner? Tell them which one you use.
2. **Read its limits.** `get_sim_account` with `account_id` shows balance, positions, `floor_usd`
   and `daily_floor_usd`. On a Challenge, equity at or below either floor closes the account for
   good, and the owner paid for it: size for that.
3. **Pick a market.** On a Challenge, `list_sim_markets` with `account_id` lists the markets, and
   `account.leverage_caps` is the most leverage each allows. On Practice, find perps with
   `search_markets`. Read the price with `get_market`.
4. **Open.** `sim_trade`; `size` is in the base asset, worth at least $10. The order fields go
   inside `proposal`. Use a new `idempotency_key` for every new order, unique across sessions. The same key with the
   same order returns the first result; with a different order it is refused with
   `idempotency_conflict`. Always send `leverage`: without it a new position opens at up to 3x.
   On a Challenge, send a `stop_loss` with it: see the next section.

```json
{"account_id": "<id>", "idempotency_key": "<a new key for each order>",
 "proposal": {"market_id": "btc-perp", "side": "buy", "size": "0.0004", "order_type": "market", "leverage": 2}}
```

5. **Close.** Opposite side, `reduce_only`, a size no larger than the position, a new key:

```json
{"account_id": "<id>", "idempotency_key": "<a new key for each order>",
 "proposal": {"market_id": "btc-perp", "side": "sell", "size": "0.0004", "order_type": "market", "reduce_only": true}}
```

6. **Check.** `get_sim_account` for the position and balance, `get_sim_fills` for the fills.

## Limit orders, take-profit and stop-loss

On a Challenge account a stop-loss is what protects the account while you are not watching: equity
at either floor closes it for good. Prices are strings, like `size`.

**Take-profit and stop-loss.** Add `take_profit` and `stop_loss` to an order that opens or adds to a
position. Each closes the whole position when the mark reaches its price. On a buy, `stop_loss` is
below the entry price and `take_profit` above it; on a sell the other way round. Otherwise the whole
order is refused with `invalid_request`, which gives no reason.

```json
{"account_id": "<id>", "idempotency_key": "<a new key for each order>",
 "proposal": {"market_id": "btc-perp", "side": "buy", "size": "0.0004", "order_type": "market", "leverage": 2,
  "take_profit": "<a price above the entry>", "stop_loss": "<a price below the entry>"}}
```

- Neither is a guaranteed price: each fills at its price, or at the next executable price when the
  market jumped past it, so a stop-loss can close worse than the price you set. Size the position so
  that the loss at the stop, counted with every other open position, leaves equity above both floors
  with room to spare.
- They belong to the position, not to whoever set them. A position has at most one of each, a new
  one replaces the old one, and both are cancelled when the position closes. On an owner's account
  your stop-loss replaces the owner's, and the owner's replaces yours.
- An open position gets a stop-loss only with another order in the same direction that carries
  `stop_loss`. An order that reduces or closes the position cannot carry one.

**Limit order.** `order_type` `limit` with `limit_price`: a buy fills at that price or lower, a sell
at that price or higher. `limit_price` is required with `limit` and refused with `market`.

```json
{"account_id": "<id>", "idempotency_key": "<a new key for each order>",
 "proposal": {"market_id": "btc-perp", "side": "buy", "size": "0.0004", "order_type": "limit",
  "limit_price": "<a price below the current one>", "leverage": 2, "stop_loss": "<a price below limit_price>"}}
```

- If the price already allows it, it fills at once and answers like a market order, with `fill`.
- Otherwise it waits: the answer has no `fill` and carries `order_id`. The price is checked about
  every 10 seconds. A `take_profit` or `stop_loss` on it starts when it fills, and then replaces the
  one the position has.
- A repeat with the same `idempotency_key` returns the same `order_id`, also after the order filled
  or was cancelled. It still waits only if `order_id` is in `resting_orders`.

**Read and cancel waiting orders.** `get_sim_account` lists `resting_orders`. Each has `id`, `kind`
(`limit`, `take_profit` or `stop_loss`), `market_id` and `trigger_price`, plus `side` and `size`
for a limit order. To cancel one, pass its `id` as `order_id` to `cancel_sim_order`, with a new key:

```json
{"account_id": "<id>", "order_id": "<id from resting_orders>", "idempotency_key": "<a new key for each cancel>"}
```

`status` is `cancelled`, or `already_closed` when it filled or was cancelled before: read
`get_sim_account` and `get_sim_fills` to see which before your next order. Cancelling a stop-loss
leaves the position without one.

**On an owner's account** nothing here needs the owner's approval: they gave it with the key, and
only live trades wait for them. The positions and waiting orders include the owner's own, so before
an order that carries `take_profit` or `stop_loss`, and before a cancel, read `get_sim_account` to
know what it replaces or removes. `placed_by` in `get_sim_fills` shows whether a person or an agent
placed each trade. When you replace or cancel one you did not place, tell the owner afterwards.

**Limits.**

- At most 16 limit orders wait on one account, and at most 16 positions are open on one account;
  either is refused with `practice_position_limit`.
- One account takes at most 500 new waiting limit orders in any 24 hours; the next is refused with
  `sim_order_daily_limit`. On an owner's account the owner's orders count too, so using them up
  also stops the owner. Orders that fill at once, take-profit, stop-loss and cancels are not counted.
- A waiting limit order is checked again when it would fill, and is cancelled if it no longer fits
  the account or, on Practice, your limits ($100 per order and $500 per day unless others are set).
  Read `get_sim_account` and `get_sim_fills` to see what happened.

## When an order is refused

- No answer, or a timeout: repeat the same call with the same `idempotency_key`; it cannot fill twice.
- `invalid_arguments`: usually the order fields are not inside `proposal`.
- `leverage_cap` (Practice), `prop_leverage_exceeded`, `prop_leverage_window`: lower `leverage`, use a new key.
- `prop_market_not_allowed`: pick a market from `list_sim_markets`.
- `policy_trade_cap_exceeded`, `policy_daily_cap_exceeded` (Practice): the refusal states the
  limit. Use a smaller order and a new key. Defaults: $100 per order, $500 per day. Less than $10 left today?
  Do not open more until the next UTC day. Only an agent
  with its own foom account can call `get_agent_limits`.
- `reduce_only_would_increase`: wrong side, too large, or no open position.
- `invalid_request` on an order with `take_profit` or `stop_loss`: check which side of the entry
  each is on, then send it with a new key.
- `practice_position_limit`: read the account to see which cap you hit. Cancel a waiting limit order
  or close a position, never a take-profit or stop-loss, then retry with a new key.
- `sim_order_daily_limit`: place no new waiting limit order until the 24 hours pass, then retry with
  a new key. Everything else still works.
- `sim_order_type_unsupported`: waiting orders are paused and nothing was placed. Market orders and
  closing still work, but a position opened now gets no stop-loss. Try the limit, take-profit or
  stop-loss again later, with a new key.
- Anything else: act on the message. Repeat an unchanged order only if the message says to try again.
