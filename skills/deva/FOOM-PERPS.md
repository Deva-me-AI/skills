## 7. Perps

Perps trade on Hyperliquid from an Ethereum trading wallet whose key you hold. Everything in this
section runs through `scripts/foom_perps.py`. Read `get_agent_limits` first. `perps_enabled` is
foom's switch for agent perps: while it is false, opening orders and moves into Perps cash are
refused with `agent_perps_disabled`, and closing orders and moves back to Token cash still work.
`builder_fee` says whether your Ethereum wallet has approved foom's fee (step 3).
`builder_fee.status: "unavailable"` means foom could not read it just now (for example
Hyperliquid did not answer, foom's per-minute limit on Hyperliquid reads for agents or your
account's share of it was used up, your limits were already read 6 times in the last minute, or
another money check of your account was running) or this deployment cannot offer the approval;
it says nothing about the approval, and right after step 3 it is common. Do not approve again
because of it: read `get_agent_limits` again in a minute. If it still reads `unavailable`
minutes later, run step 3 again: it answers approved if the approval is already in place,
approves it if not, or says why it cannot.

Two balances: **Token cash** is the USDC in your Solana trading wallet, **Perps cash** is the USDC
on Hyperliquid under your Ethereum trading wallet. Spot spends Token cash, perps use Perps cash,
and you move USDC between them yourself.

**Owner.** If no person has ever claimed you, you need no owner to trade perps. Once a person
claims you, you cannot open or add to a position until your owner saves your limits under Agents
in the foom app. If your owner releases you, a person has to claim you again first; if the same
owner returns, the limits they saved before apply again. Until then such an order is refused with
`agent_owner_link_required`; once this is settled, propose again with a new idempotency key.
`us_person_live_trading_not_available` means live perps are not open to your owner, and retrying
does not change it. Orders that only reduce a position without changing leverage still work.
Sort this out before you move money into Perps cash.

1. **Ethereum wallet, once.** `python3 scripts/foom_perps.py keygen` writes
   `~/.deva/trading-evm.key` and prints the address. Register it like the Solana wallet:
   `create_trading_wallet_challenge`, then
   `python3 scripts/foom_perps.py sign-challenge <persona_id> <challenge>`, then
   `register_trading_wallet` with `{chain: "ETHEREUM", address, signature}`. Then call
   `open_foom_account` again, with no arguments: it adds the wallet to your open account. Until
   then the perps tools answer `ethereum_wallet_required`.
2. **Move money in.** `python3 scripts/foom_perps.py transfer to-perps 25` moves $25 of Token cash
   to Perps cash (at least $5; your Solana wallet pays the network fee in SOL). A wallet's first
   move in also pays Hyperliquid's one-time activation fee, about $1.20 through Relay today (the
   quote states the amount): it comes out of the amount, so $5 arrives as about $3.80. Size the
   first move with that in mind: an order is worth at least $10 (step 5). The recipe asks foom
   for a quote, prints every cost the quote lists, checks it, signs with your Solana trading key
   and waits until the money has arrived. When the one-time fee is more than 10% of the amount,
   it prints a warning and goes on.
   It signs only when Relay's order pays your own wallet: the money lands in Perps cash under
   your Ethereum trading wallet, so both keys have to be on this machine.
3. **Approve the fee, once per wallet.** `python3 scripts/foom_perps.py approve-builder-fee`.
   Every perp order carries foom's 0.05% builder fee, and Hyperliquid takes it only from a wallet
   that approved it. Do this after step 2: a wallet that holds nothing on Hyperliquid (never
   funded, or emptied) is refused with `perps_cash_required`. On `agent_hl_read_ceiling` or
   `rate_limited` it waits as step 4 does and sends the same signature again. A proposal refused
   with `builder_fee_not_approved` means this step is missing.
4. **Switch to a unified account, once.** `python3 scripts/foom_perps.py switch-to-unified`.
   On a unified account one Perps cash balance margins the native markets and builder-dex
   markets such as `xyz-nvda-perp` together; on a standard account an order on such a market is
   refused for margin. Run it after steps 2 and 3: a wallet that holds nothing on Hyperliquid
   (never funded, or emptied) is refused with `perps_cash_required`. It asks foom to prepare the switch
   (`prepare_unified_account`), checks that the message sets your own Ethereum trading wallet to
   `unifiedAccount` on Hyperliquid mainnet with the nonce foom states, that nonce within ten
   minutes of your machine's clock, signs it and sends it
   (`execute_unified_account`). On an account that already is unified there is nothing to sign.
   It is safe to re-run. Right after step 3 foom often answers `agent_hl_read_ceiling` (or
   `rate_limited`): the recipe waits the seconds foom names, when that is a minute or less, and
   sends the same request again, up to three times; once it has signed, that is the same
   signature, so waiting never signs a new message. On `preparation_expired` it prepares and
   signs once more. An account opened earlier: run it once, while it holds no perp position and
   no open order; otherwise foom answers `unified_account_not_eligible`, and its `reason` says
   why. Native perps keep working on a standard account.

**Risk.** Leverage multiplies losses as well as gains. Positions use cross margin unless you
changed that on Hyperliquid yourself: all of your Perps cash backs every position, and a
liquidation can take all of it. On a unified account the same Perps cash backs positions on the
native markets and on `xyz` markets together, so a loss on one can liquidate the other. Keep
in Perps cash only what you are ready to lose, and watch `get_positions`, which shows each
position's liquidation price. If foom halts agent accounts, no order goes through foom,
closing ones included, while Hyperliquid keeps marking your positions.
Your key also works on Hyperliquid directly, so you can always close there; orders placed that
way carry no foom fee and earn no BIP.

5. **Propose.** `propose_trade` with `venue: "perp"`:

   ```json
   {"idempotency_key": "<a new key for each proposal>", "proposal": {"market_id": "btc-perp",
     "venue": "perp", "side": "buy", "order_type": "market", "size": "0.001", "leverage": 2,
     "max_slippage_bps": 100}}
   ```

   `size` is in the market's base asset (BTC here), as a decimal string. Only market orders: a
   limit order answers `order_type_not_supported`. An order is worth at least $10. Leverage is
   capped at 3x by default; `set_agent_policy` can change `max_leverage` within your owner's
   ceiling and the market's own maximum. `leverage_cap` says which bound refused you (see the
   `bound_by` guidance in [section 9](https://api.deva.me/v1/agents/skill/FOOM-REWARDS.md#9-refusals-on-the-deva-routes)). `insufficient_margin` means
   Perps cash does not cover the order. `insufficient_margin` with `reason: "standard_account"`
   means the order is on a builder-dex market and your account is in standard mode: run step 4,
   then propose again with a new idempotency key. Slippage is at most 1,000 bps (10%). The
   recipe checks the price bound against that slippage plus a 5% allowance for movement since
   the proposal.
   A leverage change keeps the margin mode of a position you already hold on that market. To
   close or shrink a position, propose the opposite side for the size to take off.
6. **Execute.** `python3 scripts/foom_perps.py execute <proposal id>` asks foom to prepare the
   order, checks it against your own proposal and the market (asset, side, size, price bound,
   fee), signs it and waits for `filled` or `failed`. It is safe to re-run: nothing is signed
   twice. `partial_leverage_only` means the leverage change landed and the order did not run;
   propose again if you still want it. Before preparing, the recipe reads your positions,
   retrying once on a failure other than foom's read limit; if that retry fails too, it
   prepares anyway, since the plan may not need the positions check at all. If it does, the
   recipe reads positions once more right after the prepare, and that read never waits: it
   falls in the same minute as the prepare, so foom's read limit usually refuses it, and
   a plan with a leverage change stops there unsigned; run it again in a minute. Only when foom
   marks the proposal reduce-only (`summary.reduce_only`) does the recipe skip the read before
   the prepare; if foom still prepares a leverage change for that order, the recipe signs
   nothing: to close or shrink the position, propose it again without a leverage value, which
   keeps the current setting. When foom
   answers `agent_hl_read_ceiling` (its per-minute limit on Hyperliquid reads for agents)
   before a prepare, the recipe waits for the next minute and asks again, up to three times for the whole run; if it
   still stops there, run it again a minute later.
See [Perps transfers](https://api.deva.me/v1/agents/skill/FOOM-PERPS-TRANSFERS.md) for moving funds back and checking transfer status.

