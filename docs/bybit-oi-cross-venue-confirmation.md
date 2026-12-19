# Bybit OI cross-venue confirmation (research only)

This isolated workflow asks whether Binance OI event candidates are independently
confirmed by Bybit linear-perpetual open interest. It does not modify production
signals, Telegram publishing, Render, exchange accounts, or order execution.

## Data

- Frozen Binance three-year M15 price/funding snapshot and Binance daily OI
  metrics snapshot from the completed OI event-study artifact.
- Bybit V5 public linear OI history at 15-minute intervals, paginated with the
  documented nextPageCursor (maximum 200 rows per page).
- Bybit documents linear USDT open interest in base-asset units and provides
  the query range back to a symbol's launch time. See the
  [official Bybit endpoint documentation](https://bybit-exchange.github.io/docs/v5/market/open-interest).
- Bybit base-asset OI is converted to USDT notional using the last completed
  Binance M15 close at or before the Bybit observation timestamp. This is a
  consistent underlying-price proxy, not an exact Bybit mark-price valuation.

## Frozen confirmation rules

The Binance event definitions and timestamps are held fixed. No thresholds are
optimized using Bybit results.

- OI flush + reclaim: Bybit OI notional must also fall at least 1.5% over the
  previous four M15 bars.
- Crowded long unwind: Bybit OI notional must also fall at least 1.0% over the
  previous four M15 bars.
- OI compression breakout: Bybit OI notional must expand at least 1.0% over
  the previous four M15 bars.

Each family is reported as all Binance candidates, Bybit-confirmed candidates,
and candidates not confirmed by Bybit. Each group is evaluated on the same
chronological 60/20/20 splits with forward-window boundary events dropped.
Forward returns subtract the fixed 0.12% round-trip cost.

## Interpretation limits

This is **cross-venue confirmation**, not an independent strategy backtest:
Binance prices and Binance-defined candidate events remain fixed. A positive
confirmed subset does not prove that the filter is tradable or robust.

Historical API observation timestamps do not prove historical real-time
availability. Bybit and Binance archive publication-time provenance is not
verified, so strict point-in-time validity is not claimed. OI quantity-to-notional
conversion uses Binance closes and may differ from Bybit mark-price valuation.
No order-book depth, partial fills, market impact, funding costs, portfolio
concurrency, or liquidation simulation is included. Bootstrap intervals do not
correct for serial dependence or multiple testing.

All results remain research-only and promotion_decision=hold. A candidate
must survive a fresh untouched holdout, an executable portfolio backtest and
demo forward validation before any production consideration.


## Execution status (2026-12-19)

The research runner currently executes on a GitHub-hosted runner in the United
States. Bybit's official integration guidance states that US IP addresses are
restricted and return HTTP 403. Both documented global mainnet REST domains
(`api.bybit.com` and `api.bytick.com`) returned 403 from that runner, so no
Bybit history was downloaded and **no cross-venue performance result exists**.
This is a data-access limitation, not a strategy pass or fail. The workflow
must only be rerun from an environment where Bybit explicitly permits public
API access; no proxy or geographic restriction bypass is used. See
[Bybit integration guidance](https://bybit-exchange.github.io/docs/v5/guide).
