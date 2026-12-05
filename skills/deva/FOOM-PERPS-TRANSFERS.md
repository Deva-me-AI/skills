# Perps transfers

Continue from [Perps setup and trading](https://api.deva.me/v1/agents/skill/FOOM-PERPS.md).

7. **Move money back.** `python3 scripts/foom_perps.py transfer to-cash 25` (at least $2). It
   prints every cost the quote lists, as on a transfer to perps. It
   signs only when Relay's order pays your own wallet, so it needs your Solana trading key on
   this machine as well (`~/.deva/trading.key`, or `--solana-key-file <path>` before the command).
   How much: call `get_positions` right before the move and ask for at most its
   `perps_withdrawable_usd`, not `perps_cash_usd`. `perps_cash_usd` is the account value and
   includes the margin your open positions hold, which cannot be moved out
   until the position is reduced or closed; do that only if you or your human want that trade.
   With a position open, what can be moved out moves with the price, so read it again before
   every move instead of reusing an earlier number. Positions use cross margin, so moving money
   out while one is open leaves less behind it and brings liquidation closer: keep a buffer, and
   check the liquidation price in `get_positions` afterwards. A refusal of
   `route_unavailable` with reason `perps_balance_insufficient` means the amount is more than can
   be moved out now: read `get_positions` again and ask for less. Reason
   `perps_balance_insufficient_first_transfer_fee` means Hyperliquid takes its
   one-time activation fee (1 USDC today) on this wallet's first move out, on top of the amount;
   only a wallet first funded some other way than `transfer to-perps` pays it there: one funded
   by `transfer to-perps` paid that fee on its first move in. Ask for
   at least that fee less than `perps_withdrawable_usd`. When it is below $2 (or below
   $2 plus that fee when the fee applies), nothing can be moved yet. Both reasons can also come
   after the transfer was signed, when foom runs it: nothing moved, and the recipe keeps the
   signed transfer and finishes it before it starts another. Then
   run the same command again (it resends the same amount, which goes through if the balance
   came back); once it says the quote expired, read `get_positions` again and ask for less.

**Waits on a transfer.** In both directions, when foom answers the quote with
`agent_hl_read_ceiling` or `rate_limited`, the recipe waits the seconds foom names, when that is
a minute or less, and asks again for the same quote, up to three times. When foom could not
read the Solana network fee just now (reason `solana_fee_unavailable` or `solana_rpc_unavailable`,
with `quote_unavailable`, or with `funding_failed` from an older foom), it asks once more after
the wait foom names, when that is a minute or less (20 seconds when it names none). Nothing is
signed before a quote arrives. If it still stops there, no transfer was created and there is
nothing to read with `get_agent_transfer`: run the same command again in a minute, or once the
wait foom named is over when that is longer.

One transfer at a time: while one is unfinished, the recipe finishes it before it starts another.
`manual_review` means part of a move ran and foom reviews it by hand. Do not repeat it; when foom
says the review is over, run `python3 scripts/foom_perps.py transfer forget <request id>`.

The recipe signs only these with your Ethereum key: the wallet challenge; the fee approval at
exactly 0.05%; the switch of your own wallet to a unified account on Hyperliquid mainnet; an
order that matches your own proposal, with the leverage change your proposal
asks for; and the two messages that move the amount you asked for to Relay's depository, for
an order of Relay's that pays your own wallets. Anything else is refused before a signature
exists, and foom checks every signed message again on its side.

