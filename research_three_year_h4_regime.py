"""Three-year H4 regime attribution for frozen H1 LONG/SHORT candidates.

Research-only diagnostic. No parameter tuning, no production imports, and the
final chronological 20% is deliberately excluded from trade outcome scoring.
Funding is not applied here: the current archive model uses a trade-close proxy
rather than the exact exchange settlement mark, so this diagnostic isolates
price-action edge and avoids presenting approximate funding as exact.
"""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from research_strategy_1h import (
    WARMUP_BARS, H1_MS, aggregate_closed_1h, chronological_split, metrics,
    backtest_symbol as backtest_short,
)
from research_strategy_1h_long import backtest_symbol as backtest_long
from research_h4_regime import (
    aggregate_closed_4h, prepare_indicators, _attach_regime, REGIMES,
)


def evaluate(snapshot):
    periods = ("train_early", "train_late", "validation")
    directions = {"SHORT": backtest_short, "LONG": backtest_long}
    results = {
        direction: {
            period: {regime: {"trades": [], "by_coin": {}} for regime in REGIMES}
            for period in periods
        }
        for direction in directions
    }
    period_days = {period: None for period in periods}
    symbols = []

    for coin, m15 in snapshot["candles"].items():
        hourly = aggregate_closed_1h(m15)
        if len(hourly) < WARMUP_BARS + 1200:
            continue
        symbols.append(coin)
        train_end, validation_end = chronological_split(hourly)
        mid = WARMUP_BARS + (train_end - WARMUP_BARS) // 2
        windows = {
            "train_early": (WARMUP_BARS, mid),
            "train_late": (mid, train_end),
            "validation": (train_end, validation_end),
        }
        h4 = aggregate_closed_4h(hourly)
        h4_indicators = prepare_indicators(h4)

        for period, (start, end) in windows.items():
            span_days = max(1 / 24, (hourly[end - 1]["t"] - hourly[start]["t"] + H1_MS) / 86_400_000)
            old = period_days[period]
            period_days[period] = span_days if old is None else min(old, span_days)

            for direction, runner in directions.items():
                trades = runner(coin, hourly, start_index=start, end_index=end)
                attributed = _attach_regime(trades, hourly, h4, h4_indicators)
                for regime in REGIMES:
                    selected = [trade for trade in attributed if trade["h4_regime"] == regime]
                    if selected:
                        bucket = results[direction][period][regime]
                        bucket["trades"].extend(selected)
                        bucket["by_coin"][coin] = selected

    report = {
        "source": "Binance USD-M three-year public archive snapshot",
        "symbols_tested": sorted(symbols),
        "period_split": "Per symbol chronological 60/20/20; train split into early/late halves; validation 20%; final 20% holdout not scored",
        "regime_definition": "At H1 signal close use latest fully completed UTC-aligned H4 candle; ADX<18=sideways, otherwise EMA50>EMA200=uptrend, EMA50<EMA200=downtrend.",
        "funding": "Excluded from this diagnostic because the separate archive run used a prior trade-price close as a settlement-mark proxy, not the exact Binance mark price.",
        "execution_costs": "Frozen H1 strategy round-trip fee model 0.12%; stop-gap and stop-first OHLC handling inherited unchanged.",
        "holdout_scored": False,
        "directions": {},
    }
    for direction in directions:
        report["directions"][direction] = {}
        for period in periods:
            report["directions"][direction][period] = {}
            for regime in REGIMES:
                bucket = results[direction][period][regime]
                trades = bucket["trades"]
                per_coin = bucket["by_coin"]
                stats = metrics(trades, period_days[period] or 1.0)
                positive_coins = sum(sum(float(t["r"]) for t in rows) > 0 for rows in per_coin.values())
                minimum = 20 if period == "validation" else 30
                pf = stats["profit_factor"]
                passes = (
                    stats["trades"] >= minimum
                    and isinstance(pf, (int, float)) and pf >= 1.05
                    and (stats["total_r_non_portfolio"] or 0) > 0
                    and positive_coins >= 5
                )
                report["directions"][direction][period][regime] = {
                    **stats,
                    "positive_coins": positive_coins,
                    "diagnostic_gate": passes,
                }
        # A regime is only a robust conditional candidate if it clears every
        # period gate. This is diagnostic only; it is not automatically tradable.
        for regime in REGIMES:
            report["directions"][direction]["regime_robustness"] = report["directions"][direction].get("regime_robustness", {})
            report["directions"][direction]["regime_robustness"][regime] = all(
                report["directions"][direction][period][regime]["diagnostic_gate"]
                for period in periods
            )
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output", default="binance-three-year-h4-regime-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = evaluate(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["directions"], ensure_ascii=False, indent=2))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
