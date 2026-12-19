# Daily cross-sectional momentum portfolio (research only)

## Hypothesis
A market-neutral daily cross-sectional momentum portfolio may capture relative strength without depending on BTC direction. At each UTC daily close, rank the 11 predeclared Binance USD-M contracts by trailing close-to-close return divided by trailing 7-day realized volatility. Long the top two and short the bottom two.

## Frozen execution
- Signal on completed daily close; enter at the next UTC daily open; exit at the following daily open (one-day holding).
- 50% gross notional long and 50% gross notional short; equal weights within each side.
- Include historical funding cashflows with correct long/short sign.
- Test three predeclared momentum lookbacks: 3, 7 and 14 days. No parameter search.
- Round-trip/rebalance cost stress: 0.12%, 0.18%, 0.24% of total gross notional.
- Chronological 60/20/20 split; training split early/late; final 20% holdout remains untouched.

## Promotion gate
Each training and validation window must have at least 60 rebalance days, PF >= 1.05, positive average daily net return and max drawdown below 25%; cost stress must not reverse the result. A pass is not production approval: it requires independent holdout, portfolio execution review and forward paper validation.

## Metric definitions
- Profit factor is calculated from the sequence of daily portfolio returns, not individual legs or independent trade records.
- Compounded return and maximum drawdown are calculated from the daily rebalanced portfolio return series.

## Limitations
Only 11 large-cap contracts; no order-book depth, market impact, partial fills, margin/liquidation model, or survivorship/universe expansion audit. Funding archive is timestamp-applied but not exact mark-price reconstruction. Research only; no production changes.


## Audit correction

The original report used an inverse price ratio for short-side PnL and is superseded. The corrected short return is linear: `1 - exit_price / entry_price`. All previous headline results are provisional and invalid until a corrected CI run produces a replacement artifact.
