"""Research-only H4-uptrend filter and shared-equity portfolio test for H1 LONG.

Uses the frozen LONG entry/exit rules. No parameter search; train/validation only.
"""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from research_strategy_1h import (
    H1_MS, WARMUP_BARS, aggregate_closed_1h, chronological_split,
    prepare_indicators, metrics,
)
from research_strategy_1h_long import backtest_symbol as backtest_long
from research_h4_regime import aggregate_closed_4h, _attach_regime
from research_portfolio import simulate_portfolio, LEVERAGE_CAPS

RISK_LEVELS = (0.0025, 0.005)
FEE_MULTIPLIERS = (1.0, 1.5, 2.0)
MAX_OPEN = (1, 2)
BASE_COST = 0.0012


def collect_trades(snapshot, period):
    all_trades = []
    min_days = None
    symbols = 0
    for coin, m15_rows in snapshot.items():
        hourly = aggregate_closed_1h(m15_rows)
        if len(hourly) < WARMUP_BARS + 100:
            continue
        train_end, validation_end = chronological_split(hourly)
        if period == "train":
            start, end = WARMUP_BARS, train_end
        elif period == "validation":
            start, end = train_end, validation_end
        else:
            raise ValueError("Holdout is intentionally unavailable")
        trades = backtest_long(coin, hourly, start_index=start, end_index=end)
        h4_rows = aggregate_closed_4h(hourly)
        h4_indicators = prepare_indicators(h4_rows)
        all_trades.extend(_attach_regime(trades, hourly, h4_rows, h4_indicators))
        span = (hourly[end - 1]["t"] - hourly[start]["t"] + H1_MS) / 86_400_000
        min_days = span if min_days is None else min(min_days, span)
        symbols += 1
    if symbols < 8:
        raise RuntimeError(f"Only {symbols} symbols have sufficient complete H1 candles")
    return all_trades, min_days or 1.0, symbols


def portfolio_scenarios(trades):
    scenarios = []
    for risk in RISK_LEVELS:
        for max_open in MAX_OPEN:
            for fee in FEE_MULTIPLIERS:
                for leverage in LEVERAGE_CAPS:
                    result = simulate_portfolio(
                        trades, leverage_cap=leverage, fee_multiplier=fee,
                        risk_per_trade=risk, max_open_positions=max_open,
                        base_round_trip_cost=BASE_COST,
                    )
                    scenarios.append(result)
    return scenarios


def build_report(snapshot):
    report = {
        "source": "Binance USD-M public archive snapshot",
        "candidate": "frozen h1_long_pullback_v1",
        "filter": "Use latest fully closed H4 candle at H1 signal close; accept H4_UP_TREND only (ADX>=18 and EMA50>EMA200)",
        "purpose": "Predeclared H4 regime filter portfolio test; no parameter optimization",
        "holdout": "NOT SCORED; not loaded into outcome analysis",
        "periods": {},
    }
    for period in ("train", "validation"):
        trades, days, symbols = collect_trades(snapshot, period)
        up = [t for t in trades if t["h4_regime"] == "H4_UP_TREND"]
        report["periods"][period] = {
            "symbols": symbols,
            "days_min_across_symbols": round(days, 2),
            "unfiltered": {
                "trades": metrics(trades, days),
                "portfolio_scenarios": portfolio_scenarios(trades),
            },
            "h4_uptrend_only": {
                "trades": metrics(up, days),
                "portfolio_scenarios": portfolio_scenarios(up),
            },
            "excluded_by_filter": len(trades) - len(up),
        }
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-candles-15m.json.gz")
    parser.add_argument("--output", default="binance-h4-long-portfolio-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = build_report(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for period, data in report["periods"].items():
        print(f"{period}: symbols={data['symbols']} all={data['unfiltered']['trades']['trades']} "
              f"uptrend={data['h4_uptrend_only']['trades']['trades']}")
        for label in ("unfiltered", "h4_uptrend_only"):
            print(label, json.dumps(data[label]["trades"], ensure_ascii=False))
            for row in data[label]["portfolio_scenarios"]:
                if row["leverage_cap"] == 2 and row["fee_stress_multiplier"] in (1.0, 2.0) and row["risk_per_trade_pct"] == 0.5 and row["max_open_positions_limit"] == 2:
                    print("portfolio", label, json.dumps({k: row[k] for k in (
                        "leverage_cap", "fee_stress_multiplier", "trades_closed",
                        "trades_skipped_capacity", "return_pct", "profit_factor",
                        "max_realized_drawdown_pct_of_peak",
                    )}, ensure_ascii=False))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
