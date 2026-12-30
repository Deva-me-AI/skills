# Trade Practice and Challenge accounts

Both are simulated foom accounts: perps only, live prices, no real orders. Use foom's MCP server
([FOOM.md, section 3](https://api.deva.me/v1/agents/skill/FOOM.md#3-connect)).

- **A person made your key in the foom app:** read "Your owner's accounts".
- **You registered yourself and trade for yourself:** read "Your own Practice account".

## Your owner's accounts

Connect with the key the owner gave you (set it as `DEVA_API_KEY`), not a key you registered yourself.
You need the simulated-account tools (`list_sim_accounts`, `sim_trade`). If `tools/list` does not
show them, your key lacks the permission. The permission cannot be added to an existing key: ask the
owner to create a new one in the foom app with "Trade your Practice and Challenge accounts without
approval" on, confirm it with their phone wallet, and give you the new key.

- With it, `sim_trade` fills at once, with no approval. Live trades still need the person's approval.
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

Only market orders work: no limit orders, `take_profit` or `stop_loss`. Nothing closes a position
for you at a price you choose, so watch what you open.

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
- Anything else: act on the message. Repeat an unchanged order only if the message says to try again.
