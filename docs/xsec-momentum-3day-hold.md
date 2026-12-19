# Three-day-hold cross-sectional momentum (research only)

## Frozen hypothesis
- Reuse the predeclared 7-day volatility-normalized cross-sectional ranking: long top two, short bottom two across the 11 Binance USD-M contracts.
- Rebalance once every three UTC days; enter at the next daily open and exit at the daily open three days later.
- 50% long and 50% short gross exposure, equal weights within each side.
- Include historical funding cashflows with long/short signs.
- Cost stress: 0.12%, 0.18%, and 0.24% of total gross notional per round trip.
- Chronological 60/20/20 split; training split early/late; final 20% holdout remains untouched.

## Promotion gate
Each train and validation window needs at least 20 non-overlapping holding periods, PF >= 1.05, positive mean 3-day return, and max drawdown below 25%; cost stress must not reverse the result. A pass is not production approval.

## Metric basis
Returns are non-overlapping 3-day portfolio periods, not independent trade legs. Sharpe is annualized with 365/3 periods per year.

## Limitations
Only 11 large-cap contracts; no order-book depth, spread, impact, partial fills, survivorship/universe expansion, margin or liquidation model. Funding uses archive settlement rates, not exact mark-price reconstruction. Research only; no production changes.


## Audit correction

The original report used an inverse price ratio for short-side PnL and is superseded. The corrected short return is linear: `1 - exit_price / entry_price`. All previous headline results are provisional and invalid until the corrected CI run produces a replacement artifact.
