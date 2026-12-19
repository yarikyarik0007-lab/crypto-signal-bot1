# 30-day time-series momentum (research only)

## Frozen hypothesis
- Per coin, go long when 30-day close-to-close momentum is positive and close is above the 100-day SMA.
- Go short when momentum is negative and close is below the 100-day SMA; otherwise stay flat.
- Weight active positions inversely by trailing 20-day realized volatility; normalize total gross exposure to 1.0x.
- Rebalance every three UTC days; signal at daily close, enter next daily open, exit at the daily open three days later.
- Include historical funding cashflows; stress total round-trip costs at 0.12%, 0.18%, and 0.24%.
- Chronological 60/20/20 split; training split early/late; final 20% holdout remains untouched.

## Promotion gate
Each train and validation segment needs at least 20 active holding periods, PF >= 1.05, positive mean calendar 3-day return, and max drawdown below 25% at base costs. Higher-cost stress must not reverse the sign. A pass is not production approval.

## Metric basis
Portfolio-level non-overlapping 3-day returns, including zero-return periods when all coins are flat. This is not a margin return or leveraged account simulation.

## Limitations
Only 11 large-cap contracts; no order-book spread/depth, market impact, partial fills, survivorship/universe expansion, margin, liquidation or intraperiod mark-to-market model. Funding uses archive settlement rates, not exact settlement mark prices. Research only; no production changes.
