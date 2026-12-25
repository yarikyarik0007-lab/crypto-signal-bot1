# CRYPTO DESK — zone/retest assistant (research branch)

## Scope and safety
This is an isolated research prototype. It is not imported by `bot.py` or `strategy.py`, does not write to PostgreSQL, does not call an exchange, and cannot place orders. The live bot, Render service, production configuration and database are untouched. Do not merge or deploy this branch as a live strategy.

## Chosen style
- Setup family: support/resistance zones and retests only.
- Tempo: selective; no forced daily signal quota.
- No score, points, probability or “win-rate” label.
- Directional context: 4h and 1h must agree.
- Trigger: a recent 15m retest followed by a closed rejection candle and relative volume confirmation.
- Entry is a reference at the confirmation close; execution is only considered at the next candle open and only if it has not moved more than 0.25 ATR. Otherwise skip, never chase.

## Decision states
- `NO_TRADE`: no aligned context, no usable zone, bad data, or insufficient room.
- `WAIT_RETEST`: context and a repeated-reaction zone exist; wait for price to revisit it.
- `WAIT_CONFIRMATION`: retest happened; wait for a closed rejection candle and volume.
- `LONG` / `SHORT`: setup confirmed; a conditional plan is returned, not an instruction to trade.
- `CANCELLED`: zone invalidated or price ran too far from the retest.

## Initial prototype rules (not yet validated)
1. M15 input ends at the latest closed M15 candle. H1/H4 inputs are filtered by candle close time: only bars whose close is at or before that M15 close are used. Thus a forming 4h candle is never used as completed context. Validate the full 240-bar H1 zone lookback and 120-bar H4 trend window; reject gaps, duplicates, misalignment, invalid OHLC and negative volume.
2. Build zones from H1 confirmed pivots using the existing causal `support_zones.py` helper. Require at least two reactions and strength >=55; relevant zone must be within 0.8% of current price.
3. Require H4 and H1 EMA20/EMA50 direction to agree.
4. Retest must occur within the latest four closed M15 candles.
5. Confirmation candle body must be >=35% of its range and close in the directional 35% of the candle. Volume must be >=1.1x the previous 20-candle average.
6. Stop sits beyond the far edge of the zone plus 0.25 ATR(15m). Reject stop distance >3% of entry.
7. Require at least 2R of clear room to the nearest opposing H1 zone; target is 2R.
8. Next-open deviation cap is 0.25 ATR; if exceeded, cancel the entry.

Time alignment detail: candle timestamps are candle-open times. For an M15 candle closing at 11:00, the H1 bar opening at 10:00 is usable, but the H4 bar opening at 08:00 is still forming; the latest usable H4 bar opened at 04:00. This avoids look-ahead and the previous false synchronization requirement. The replay must still trim the current unfinished M15 candle before calling the module.\n\nThese are transparent starting hypotheses, not proven profitable rules. The numeric thresholds must be tested out of sample before any integration. Fibonacci is not a trigger in this version. No LONG/SHORT is emitted from an unclosed candle.

## Returned trade card fields
Direction/state, context, zone bounds, retest explanation, entry reference, stop, 2R target, volume ratio, next-open deviation cap, invalidation and opposing-zone obstacle. The formatter can turn these into the compact Telegram card later.

## Next validation gates
- Unit tests and syntax checks.
- Replay identical historical M15/H1/H4 data with strict time alignment and M1 resolution for dual-hit candles.
- Report all candidates, no-trade reasons, trade count, WR, PF and net R after costs; separately report unresolved.
- At least 200 out-of-sample closed trades, positive mean net R and PF >1 after fees/slippage before considering integration.
- Compare to a no-trade baseline and check regime/coin concentration.
- Only after review may a separate PR propose Telegram UI integration. No automatic execution.

## Integration boundary
This module is deliberately standalone. It must not be imported by production files until a separate explicit approval. The existing v1.1 scoring/threshold and signal lifecycle remain untouched.


## Historical replay protocol
- Public data: Binance USD-M 1m archive files. Complete, gap-free M1 bars are aggregated into M15/H1/H4; no synthetic candles or forward filling.
- Signal is evaluated after a closed M15 candle. H1/H4 are selected only when their close timestamp is at or before that M15 close.
- Entry is the next M15 open. Skip if it deviates from the confirmation close by more than 0.25 ATR(15m); re-anchor the 2R target to the executable entry.
- Exits are checked in chronological M1 order. If SL and TP are both touched in one M1 bar, count SL first. Missing M1 bars make the trade unresolved if no exit was already established.
- Research-only timeout: 240 minutes (4 hours), closed at the final M1 close; timeout is counted, not discarded.
- Costs: 0.12% fee charged once per completed trade (matching the existing research backtest's fee_R = FEE_RATE × entry/risk convention) and 0.02% slippage on each side. Each is converted to R using entry/risk. The fee convention is not a claim about the exact live account fee tier.
- Default test window is 90 days, with the last 30 days reserved as untouched OOS; 25 days before the window are used only for indicator/zone warm-up. No threshold tuning is performed on OOS.
- Report includes IS/OOS, per-symbol and per-direction results, net PF, net R, drawdown, costs, dual-hit M1 cases, unresolved data cases and candidate-state diagnostics.
