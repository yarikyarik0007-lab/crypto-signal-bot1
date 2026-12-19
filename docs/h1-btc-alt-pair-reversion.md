# H1 BTC/altcoin spread mean-reversion (research only)

Tests ten altcoin/BTC relative-value pairs using three years of Binance USD-M M15 candles and funding records, aggregated into complete UTC H1 bars.

## Frozen rules

- Rolling hedge ratio: OLS beta of altcoin on BTC over the previous 720 H1 log returns; only beta in [0.2, 3.0] is accepted.
- Spread: log(alt close) - beta * log(BTC close).
- Z-score: prior 168 H1 bars' mean and population standard deviation, excluding the current signal bar.
- Entry: signal close |z| >= 2.0; enter at next H1 open only if z remains beyond +/-1.8 and has not already crossed +/-3.5.
- High spread: short alt / long beta BTC. Low spread: long alt / short beta BTC.
- Dollar-neutral gross-notional weights are 1/(1+beta) alt and beta/(1+beta) BTC.
- Exit when close-based z reverts to +/-0.5, breaches +/-3.5, or after 72 H1 bars. Both legs exit at next H1 open. Four H1 bars cooldown.
- Costs: 0.12% round trip on total gross notional plus both legs' archived funding cashflows.

## Evaluation

All symbols are aligned to common complete H1 timestamps. Chronological 60/20/20 split; first 60% divided into early/late training; next 20% validation. Final 20% untouched and not scored. No parameter tuning.

The preliminary gate requires at least 20 trades, PF >= 1.05, positive total R, and at least four profitable pairs in each train/validation window. A pass would still require stationarity diagnostics, a fresh holdout, portfolio-level aggregation of the shared BTC leg, execution stress and demo forward validation.

## Limitations

- Rolling beta/z-score is a statistical spread proxy; no formal cointegration or stationarity test.
- PnL is a log-spread approximation, normalized by entry z-to-stop distance.
- Funding uses fixed entry hedge weights; no intra-interval hedge rebalancing or exact mark-price valuation.
- No shared-equity portfolio, concurrent BTC leg aggregation, correlation cap, depth, partial fills, market impact or intrabar mark-to-market drawdown.
- Trade-sequence drawdown is not portfolio equity drawdown; no multiple-testing correction.
- No production bot, Render, Telegram or exchange execution changes.
