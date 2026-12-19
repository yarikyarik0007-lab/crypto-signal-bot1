# H1 RSI(2) mean-reversion study (research only)

This study tests three predeclared variants on the Binance USD-M official three-year M15 archive, aggregated into complete UTC H1 candles.

## Fixed hypotheses

- LONG only in uptrend: RSI(2) <= 5, close below EMA(5), close above EMA(200).
- Symmetric trend-filtered: the LONG rule above and mirrored SHORT when RSI(2) >= 95, close above EMA(5), close below EMA(200).
- Symmetric without EMA(200) regime filter: same RSI(2)/EMA(5) triggers in both directions.

All variants use a 2 x ATR(14) stop, enter at the next H1 open, skip an adverse entry gap above 0.25 ATR, exit after a completed close crosses back through EMA(5) (filled at next H1 open), or after 24 H1 bars, followed by a fixed four-H1-bar cooldown. Stop is evaluated first on each OHLC bar. Costs are fixed at 0.12% round trip. Funding is included using the existing approximate Binance funding settlement model.

## Evaluation protocol

Per symbol, chronological 60/20/20 split. The first 60% is divided into early and late train windows; the next 20% is validation. The final 20% is untouched and not scored. The script does not optimize thresholds. All results are reported in R per trade, not portfolio return.

A preliminary robustness gate requires at least 30 trades, PF >= 1.05, positive total R, and at least four profitable coins in each train/validation window. Passing this gate is not promotion: a candidate still needs a fresh holdout, portfolio-level event simulation, execution stress, and demo forward validation.

## Limitations

- Funding uses the last fully closed M15 trade-price close as a mark-price proxy, not the exact exchange settlement mark.
- No shared-equity portfolio, position concurrency/correlation cap, order-book depth, partial fills, market impact, or intrabar mark-to-market drawdown.
- Trade-sequence drawdown is not portfolio equity drawdown.
- Three predeclared variants are compared without multiple-testing correction.
- No production strategy, bot UI, Render service, Telegram publishing, or exchange execution is changed.
