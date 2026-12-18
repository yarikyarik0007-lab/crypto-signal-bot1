"""Three-year, funding-adjusted validation of frozen research candidates.

The final chronological 20% is never scored. No parameter tuning is performed.
Funding cash flows use the last fully closed M15 close before settlement as a
mark-price proxy; this is explicitly approximate.
"""
from __future__ import annotations

import argparse
import bisect
import copy
import gzip
import json
from pathlib import Path

from research_strategy_1h import (
    WARMUP_BARS, H1_MS, aggregate_closed_1h, chronological_split, metrics,
    backtest_symbol as backtest_short,
)
from research_strategy_1h_long import backtest_symbol as backtest_long
from research_support_resistance import VARIANTS as SR_VARIANTS, backtest_symbol as backtest_sr


def build_mark_proxy(candles):
    # Only use a candle close that was fully formed by the funding timestamp.
    close_times = [int(row["t"]) + 900_000 for row in candles]
    closes = [float(row["c"]) for row in candles]
    return close_times, closes


def funding_adjustment_r(trade, events, mark_proxy):
    entry_time = int(trade["entry_time"])
    exit_time = int(trade["exit_time"])
    entry = float(trade["entry"])
    stop = float(trade["stop"])
    risk_distance = abs(entry - stop)
    if risk_distance <= 0:
        return 0.0
    close_times, closes = mark_proxy
    direction_sign = 1.0 if str(trade["direction"]).upper() == "LONG" else -1.0
    total = 0.0
    for event in events:
        stamp = int(event["t"])
        if stamp < entry_time or stamp > exit_time:
            continue
        index = bisect.bisect_right(close_times, stamp) - 1
        if index < 0:
            continue
        rate = float(event["rate"])
        mark_price = closes[index]
        # Positive funding: longs pay, shorts receive. Negative funding reverses it.
        cashflow_per_unit = -direction_sign * rate * mark_price
        total += cashflow_per_unit / risk_distance
    return total


def apply_funding_to_trade(trade, events, mark_proxy):
    result = dict(trade)
    funding_r = funding_adjustment_r(trade, events, mark_proxy)
    result["funding_r"] = round(funding_r, 6)
    result["r_before_funding"] = float(trade["r"])
    result["r"] = round(float(trade["r"]) + funding_r, 6)
    return result


def _pf(report):
    value = report.get("profit_factor")
    return float(value) if isinstance(value, (int, float)) else (99.0 if value == "infinity" else 0.0)


def _summarize(period_trades, period_days, coin_trades):
    enriched = metrics(period_trades, period_days or 1.0)
    enriched["funding_total_r"] = round(sum(float(t.get("funding_r", 0.0)) for t in period_trades), 3)
    enriched["pre_funding_total_r"] = round(sum(float(t.get("r_before_funding", t["r"])) for t in period_trades), 3)
    enriched["positive_coins"] = sum(1 for rows in coin_trades.values() if sum(float(t["r"]) for t in rows) > 0)
    return enriched


def _gate(report, minimum_trades):
    return (
        report["trades"] >= minimum_trades
        and report["total_r_non_portfolio"] > 0
        and _pf(report) >= 1.05
        and report["positive_coins"] >= 5
    )


def evaluate(snapshot):
    candles_by_coin = snapshot["candles"]
    funding_by_coin = snapshot["funding"]
    periods = ("train_early", "train_late", "validation")
    days_by_period = {p: None for p in periods}
    h1_trades = {
        "H1_SHORT_frozen": {p: [] for p in periods},
        "H1_LONG_frozen": {p: [] for p in periods},
    }
    sr_trades = {v["name"]: {p: [] for p in periods} for v in SR_VARIANTS}
    coin_trades = {
        name: {p: {} for p in periods}
        for name in list(h1_trades) + list(sr_trades)
    }
    symbols = []

    for coin, m15 in candles_by_coin.items():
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
        events = funding_by_coin.get(coin, [])
        mark_proxy = build_mark_proxy(m15)

        for period, (start, end) in windows.items():
            span_days = max(1/24, (hourly[end-1]["t"] - hourly[start]["t"] + H1_MS) / 86_400_000)
            days_by_period[period] = span_days if days_by_period[period] is None else min(days_by_period[period], span_days)

            for name, fn in (("H1_SHORT_frozen", backtest_short), ("H1_LONG_frozen", backtest_long)):
                raw_trades = fn(coin, hourly, start_index=start, end_index=end)
                adjusted = [apply_funding_to_trade(t, events, mark_proxy) for t in raw_trades]
                h1_trades[name][period].extend(adjusted)
                coin_trades[name][period][coin] = adjusted

            for variant in SR_VARIANTS:
                raw_trades = backtest_sr(coin, m15, variant, start, end)
                adjusted = [apply_funding_to_trade(t, events, mark_proxy) for t in raw_trades]
                name = variant["name"]
                sr_trades[name][period].extend(adjusted)
                coin_trades[name][period][coin] = adjusted

    if len(symbols) < 8:
        raise RuntimeError(f"Only {len(symbols)} symbols passed the snapshot gates; need at least 8")

    candidates = {}
    all_trades = {**h1_trades, **sr_trades}
    for name, by_period in all_trades.items():
        report = {}
        for period in periods:
            report[period] = _summarize(
                by_period[period], days_by_period[period] or 1.0,
                coin_trades[name][period],
            )
        gates = {
            period: _gate(report[period], 20 if period == "validation" else 30)
            for period in periods
        }
        candidates[name] = {
            "periods": report,
            "robustness_gates": gates,
            "passes_robustness_gate": all(gates.values()),
            "holdout": "NOT SCORED",
        }

    return {
        "source": "Binance USD-M public archive; three-year M15 klines and monthly fundingRate archives",
        "symbols_tested": sorted(symbols),
        "period_split": "Per symbol chronological 60/20/20; train split into early/late halves; validation 20%; final 20% holdout not scored",
        "funding_method": "At each funding calc_time within trade entry/exit timestamps, apply -direction_sign * funding_rate * last fully closed M15 close before settlement, divided by entry-stop risk distance. Positive rate means LONG pays and SHORT receives.",
        "funding_caveats": [
            "The public funding archive provides settlement rate/time; the model uses the previous completed trade-price M15 close as a mark-price proxy, not the exchange's exact settlement mark.",
            "Backtest exits are timestamped at the exit candle open although OHLC stop/target resolution occurs intrabar; settlements inside the exit candle are therefore timestamp-approximate.",
            "No spread, market impact, partial fills, liquidation tiers, intrabar portfolio MTM or shared-equity portfolio simulation.",
            "Funding archive coverage is checked before the snapshot is accepted; special/changed funding intervals are read from each row.",
        ],
        "holdout_scored": False,
        "candidates": candidates,
        "interpretation": "All R totals are aggregated trade diagnostics across symbols, not a portfolio return. Any candidate passing the gate still requires forward/demo observation before production consideration.",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output", default="binance-three-year-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = evaluate(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("symbols_tested", report["symbols_tested"])
    for name, result in report["candidates"].items():
        print(json.dumps({
            "candidate": name,
            "pass": result["passes_robustness_gate"],
            "validation": result["periods"]["validation"],
            "train_early": result["periods"]["train_early"],
            "train_late": result["periods"]["train_late"],
        }, ensure_ascii=False))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
