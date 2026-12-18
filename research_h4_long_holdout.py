"""One-time final holdout audit for the frozen H4-uptrend-only H1 LONG candidate.

Scores the previously sealed chronological holdout exactly once. No parameter
search, no tuning, and no production imports or writes.
"""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from research_strategy_1h import H1_MS, WARMUP_BARS, aggregate_closed_1h, chronological_split, prepare_indicators, metrics
from research_strategy_1h_long import backtest_symbol as backtest_long
from research_h4_regime import aggregate_closed_4h, _attach_regime
from research_portfolio import simulate_portfolio, LEVERAGE_CAPS

BASE_COST = 0.0012
RISK_LEVELS = (0.0025, 0.005)
MAX_OPEN = (1, 2)
FEE_MULTIPLIERS = (1.0, 1.5, 2.0)


def collect_holdout_trades(snapshot):
    all_trades, per_coin = [], {}
    min_days, symbols = None, 0
    for coin, m15_rows in snapshot.items():
        hourly = aggregate_closed_1h(m15_rows)
        if len(hourly) < WARMUP_BARS + 100:
            continue
        _, validation_end = chronological_split(hourly)
        start, end = validation_end, len(hourly)
        if end - start < 100:
            continue
        trades = backtest_long(coin, hourly, start_index=start, end_index=end)
        h4_rows = aggregate_closed_4h(hourly)
        h4_indicators = prepare_indicators(h4_rows)
        tagged = _attach_regime(trades, hourly, h4_rows, h4_indicators)
        all_trades.extend(tagged)
        span_days = (hourly[end - 1]["t"] - hourly[start]["t"] + H1_MS) / 86_400_000
        min_days = span_days if min_days is None else min(min_days, span_days)
        symbols += 1
        per_coin[coin] = {
            "all_long_trades": metrics(tagged, span_days),
            "h4_uptrend_long_trades": metrics([t for t in tagged if t["h4_regime"] == "H4_UP_TREND"], span_days),
        }
    if symbols < 8:
        raise RuntimeError(f"Only {symbols} symbols have sufficient holdout history; need at least 8")
    return all_trades, min_days or 1.0, symbols, per_coin


def portfolio_scenarios(trades):
    rows = []
    for risk in RISK_LEVELS:
        for max_open in MAX_OPEN:
            for fee in FEE_MULTIPLIERS:
                for leverage in LEVERAGE_CAPS:
                    rows.append(simulate_portfolio(
                        trades, leverage_cap=leverage, fee_multiplier=fee,
                        risk_per_trade=risk, max_open_positions=max_open,
                        base_round_trip_cost=BASE_COST,
                    ))
    return rows


def build_report(snapshot):
    all_trades, days, symbols, per_coin = collect_holdout_trades(snapshot)
    uptrend = [t for t in all_trades if t["h4_regime"] == "H4_UP_TREND"]
    return {
        "source": "Binance USD-M public archive snapshot",
        "candidate": "frozen h1_long_pullback_v1",
        "filter": "H4_UP_TREND only; latest fully closed H4 candle at H1 signal close; ADX>=18 and EMA50>EMA200",
        "purpose": "One-time final holdout audit after frozen train/validation research; no optimization",
        "holdout_scored": True,
        "parameter_changes": False,
        "symbols": symbols,
        "days_min_across_symbols": round(days, 2),
        "all_long": {"trades": metrics(all_trades, days), "portfolio_scenarios": portfolio_scenarios(all_trades)},
        "h4_uptrend_only_long": {"trades": metrics(uptrend, days), "portfolio_scenarios": portfolio_scenarios(uptrend)},
        "excluded_by_h4_filter": len(all_trades) - len(uptrend),
        "per_coin": per_coin,
        "limitations": [
            "The holdout is scored once and must not be used for parameter tuning.",
            "Costs are approximated at 0.12% round trip and stressed at 1.5x and 2.0x.",
            "Funding rates, order-book depth, partial fills and exchange-specific liquidation tiers are not modeled.",
            "Portfolio drawdown is realized-close only; intrabar mark-to-market drawdown is unavailable.",
            "This is a historical research simulation, not a return forecast or production authorization.",
        ],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-candles-15m.json.gz")
    parser.add_argument("--output", default="binance-h4-long-holdout-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = build_report(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for label in ("all_long", "h4_uptrend_only_long"):
        print(label, json.dumps(report[label]["trades"], ensure_ascii=False))
        for row in report[label]["portfolio_scenarios"]:
            if row["risk_per_trade_pct"] == 0.5 and row["max_open_positions_limit"] == 2 and row["leverage_cap"] == 1 and row["fee_stress_multiplier"] in (1.0, 1.5, 2.0):
                print("portfolio", label, json.dumps({k: row[k] for k in (
                    "fee_stress_multiplier", "trades_closed", "trades_skipped_capacity",
                    "return_pct", "profit_factor", "max_realized_drawdown_pct_of_peak",
                )}, ensure_ascii=False))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
