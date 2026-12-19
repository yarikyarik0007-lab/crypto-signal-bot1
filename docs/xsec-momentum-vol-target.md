# BTC volatility-targeted cross-sectional momentum (research only)

Fixed hypothesis: preserve the 7-day volatility-normalized cross-sectional ranking, long top two and short bottom two with equal 50/50 side exposure, rebalance/hold every three days. Scale total gross exposure using BTC's trailing 20-day realized volatility to a fixed 40% annualized target, capped at 1.0x. Signal at daily close, enter next UTC daily open. Costs 0.12%, 0.18%, 0.24% scale with deployed gross exposure; archived funding cashflows included.

Chronological 60/20/20 split with early/late training and validation. Final 20% remains untouched. Promotion gate: at least 20 periods in each segment, PF >= 1.05, positive mean 3-day net return, max drawdown <25%, and no sign reversal under fee stress.

No parameter sweep. Daily OHLC execution proxy; no spread/depth/impact/partial fills, margin/liquidation or intraperiod mark-to-market. Funding is timestamp-applied, not exact mark-price reconstruction. 11 large-cap contracts only. Research only; no production changes.


## Audit correction

The short-side price PnL uses the linear return `1 - exit_price / entry_price`, not the inverse price ratio. The original uncorrected artifact is superseded and must not be used. CI is rerun after this correction; all previous headline results are provisional and invalid until the corrected run completes.
