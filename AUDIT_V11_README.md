# CRYPTO DESK v1.1 — read-only audit helpers

This branch is isolated from main. Nothing here is deployed and no live strategy settings are changed.

## Files
- audit_v11_export.sql — read-only export of the 78 stored v1.1 backtest rows. Fields not persisted by the original backtest are explicitly NULL.
- audit_v11_m1.py — public BingX 1m replay of each trade's first 15m window.

## Run
1. Export the result of audit_v11_export.sql to CSV.
2. Run: `python audit_v11_m1.py v11_export.csv --output v11_m1_audit.csv --summary v11_m1_summary.json`

The M1 script keeps original SL/TP levels, enters at the first 1m candle open in the next 15m window, and assumes stop-first when both levels are touched inside one 1m candle. It does not write to PostgreSQL or submit orders.

## Important limitations
The v1.1 database schema does not persist ADX, ATR, volume ratio, zone touch count/age, Fibonacci selection, or zone distance. The original source stores one combined 0.12% cost term; commission and slippage cannot be separated from stored rows. Entry/exit timestamps are both the next 15m candle's open timestamp, not actual fill/exit timestamps.
