# Strategy v1.3 research variants

Research-only. This branch does not alter production signals or Demo execution.

## Public references reviewed

- `freqtrade/freqtrade-strategies`: public examples include Bandtastic (Bollinger Bands with optional RSI/MFI/EMA guards), Strategy001 (EMA trend plus Heikin-Ashi candle confirmation), and MultiMa (multi-moving-average trend logic).
- `freqtrade/freqtrade`function raw() { [native code] } advanced orderflow documentation: explains trade-level bid/ask volume, delta, footprint and stacked imbalance concepts. The historical Binance Vision klines used in this backtest contain OHLCV only, so they cannot reproduce true trade-level orderflow.

The public strategies repository is GPL-3.0. This implementation uses independently written indicator logic and does not copy its strategy source code. The upstream project explicitly warns that examples are educational and require backtesting on the intended pairs, timeframe and date range.

## Variants compared

All variants retain the same zone reclaim, H1/H4 alignment, relative-volume gate, Fib confluence, structural stop, 2R target, M1 exit resolution, and costs.

- `baseline`: existing zone strategy.
- `ha_trend`: additionally requires two completed Heikin-Ashi candles to confirm direction and M15 close to be on the correct side of EMA20.
- `bb_rsi_mfi`: additionally requires a Bollinger Band re-entry and RSI/MFI confirmation. This is a mean-reversion confirmation layered on the zone setup.

## Test protocol

- 90-day default window, all 11 symbols.
- Signal inputs use completed M15/H1/H4 bars only.
- Entries use the first M1 open after the M15 signal close.
- Exits use subsequent M1 bars; stop wins when SL and TP are both touched in one minute.
- 0.12% round-trip fees and 0.02% slippage per side.
- Compare each variant separately by direction and symbol.
- No variant is promoted based only on in-sample performance. A later unseen holdout period is required.
- No live or Demo execution hooks are added.

## Important limitation

Heikin-Ashi and Bollinger/RSI/MFI are OHLCV-derived. True orderflow (bid/ask delta and footprint imbalance) is intentionally not fabricated from candle volume. It requires historical trade prints or exchange-provided aggressor-side data.
