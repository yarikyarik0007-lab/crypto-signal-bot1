# H1 entry + H4 trend + BTC regime (research only)

- Signal is evaluated after a completed H1 candle.
- H4 EMA20/EMA50 trend and BTC close-vs-EMA200 regime use only H4 bars whose close time has passed.
- Entry is the next H1 open, not the signal candle close.
- Stop distance is based on signal H1 ATR; target is fixed R multiple.
- If stop and target touch in the same H1 candle, stop wins. Adverse stop gaps fill at the candle open; targets fill at the target price.
- Maximum holding period is 72 H1 bars; otherwise close at the final bar close.
- Funding cashflows are included with a last-closed-M15-close mark proxy.
- Six predeclared variants are tested at 0.12%, 0.18%, and 0.24% round-trip costs.
- Chronological 60/20/20 split; train is divided early/late; final 20% holdout is not scored.
- Results are per-trade R across coins, not a shared-equity portfolio backtest. Concurrent positions and capital constraints are not modeled.
- Research only. No production strategy, Render service, or Telegram messages are changed.
