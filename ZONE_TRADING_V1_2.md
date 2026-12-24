# Zone Trading v1.2 — research only

This branch adds an isolated research engine. It is not imported by the production bot and cannot place orders.

## Signal concept
- H4 EMA20/EMA50 regime.
- M15 repeated, confirmed support/resistance zones.
- Reclaim/rejection candle at the zone.
- Relative volume >= 1.25x previous 20 completed M15 candles.
- Confluence with 0.5 / 0.618 / 0.786 Fibonacci retracement within 0.6%.
- Structural stop beyond the zone with ATR buffer; initial target 2R.
- Optional M1 candle confirmation for entry timing.

## Execution simulation
Use minute OHLCV candles after the signal timestamp to resolve SL/TP. If both are touched in one minute, count the stop first. A timeout remains OPEN and must be marked to market separately; never count it as a win.

## Required next research step
Build an aligned M1/M15/H1/H4 historical dataset for all 11 symbols, use walk-forward train/test windows, include fees and slippage, and report LONG/SHORT separately. No live integration until out-of-sample results are independently positive and robust.
