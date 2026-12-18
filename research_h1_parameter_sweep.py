"""Bounded H1 pullback parameter sweep with chronological robustness gates.

Research-only. Uses Binance USD-M public archive snapshot. It evaluates a
predeclared grid on train-early, train-late and validation only. The final
holdout is never read or scored by this script.
"""
from __future__ import annotations

import argparse
import copy
import gzip
import json
from pathlib import Path

from research_strategy_1h import (
    WARMUP_BARS, H1_MS, aggregate_closed_1h, chronological_split, metrics,
)
from research_strategy_1h import backtest_symbol as backtest_short
from research_strategy_1h import CANDIDATE as SHORT_BASE
from research_strategy_1h_long import backtest_symbol as backtest_long
from research_strategy_1h_long import CANDIDATE as LONG_BASE
from research_portfolio import simulate_portfolio

BASE_COST = 0.0012
ADX_LEVELS = (15.0, 18.0, 22.0)
STOP_LEVELS = (1.75, 2.25, 2.75)
RSI_BANDS = {
    "LONG": ((42.0, 62.0), (45.0, 65.0), (50.0, 70.0)),
    "SHORT": ((30.0, 50.0), (35.0, 55.0), (40.0, 60.0)),
}


def build_grid():
    configs = []
    for direction, base in (("LONG", LONG_BASE), ("SHORT", SHORT_BASE)):
        for band_index, (rsi_min, rsi_max) in enumerate(RSI_BANDS[direction], 1):
            for adx_min in ADX_LEVELS:
                for stop_atr in STOP_LEVELS:
                    cfg = copy.deepcopy(base)
                    cfg.update({
                        "name": f"{direction.lower()}_rsi{band_index}_adx{int(adx_min)}_stop{str(stop_atr).replace('.', 'p')}",
                        "rsi_min": rsi_min,
                        "rsi_max": rsi_max,
                        "adx_min": adx_min,
                        "stop_atr": stop_atr,
                        "take_r": 3.0,
                        "entry_ttl_bars": 2,
                        "cooldown_bars": 16,
                        "fee_rate_round_trip": BASE_COST,
                    })
                    configs.append(cfg)
    return configs


def _pf(m):
    value = m.get("profit_factor")
    return float(value) if isinstance(value, (int, float)) else (99.0 if value == "infinity" else 0.0)


def _window_metrics(trades, days):
    return metrics(trades, days if days > 0 else 1.0)


def collect(snapshot):
    configs = build_grid()
    buckets = {cfg["name"]: {p: [] for p in ("train_early", "train_late", "validation")} for cfg in configs}
    per_coin = {cfg["name"]: {} for cfg in configs}
    periods_days = {p: None for p in ("train_early", "train_late", "validation")}
    tested = 0

    for coin, m15 in snapshot.items():
        h1 = aggregate_closed_1h(m15)
        if len(h1) < WARMUP_BARS + 500:
            continue
        train_end, validation_end = chronological_split(h1)
        early_end = int(train_end * 0.5)
        windows = {
            "train_early": (WARMUP_BARS, early_end),
            "train_late": (early_end, train_end),
            "validation": (train_end, validation_end),
        }
        indicators_days = {}
        for period, (start, end) in windows.items():
            days = (h1[end - 1]["t"] - h1[start]["t"] + H1_MS) / 86_400_000
            periods_days[period] = days if periods_days[period] is None else min(periods_days[period], days)
            indicators_days[period] = days

        for cfg in configs:
            fn = backtest_long if cfg["direction"] == "LONG" else backtest_short
            coin_rows = {}
            for period, (start, end) in windows.items():
                trades = fn(coin, h1, config=cfg, start_index=start, end_index=end)
                buckets[cfg["name"]][period].extend(trades)
                coin_rows[period] = _window_metrics(trades, indicators_days[period])
            per_coin[cfg["name"]][coin] = coin_rows
        tested += 1

    if tested < 8:
        raise RuntimeError(f"Only {tested} symbols had enough complete H1 history; need at least 8")

    reports = []
    for cfg in configs:
        period_report = {
            p: _window_metrics(buckets[cfg["name"]][p], periods_days[p] or 1.0)
            for p in ("train_early", "train_late", "validation")
        }
        positive_coins = {
            p: sum(
                1 for c in per_coin[cfg["name"]].values()
                if c[p]["total_r_non_portfolio"] > 0
            )
            for p in ("train_early", "train_late", "validation")
        }
        # A candidate must show a usable sample and positive net edge in each
        # chronological segment, not just a high pooled PF.
        gates = {
            p: (
                period_report[p]["trades"] >= (20 if p == "validation" else 30)
                and period_report[p]["total_r_non_portfolio"] > 0
                and _pf(period_report[p]) >= 1.05
                and positive_coins[p] >= 5
            )
            for p in ("train_early", "train_late", "validation")
        }
        passes = all(gates.values())
        portfolio = {}
        if passes:
            for p in ("train_early", "train_late", "validation"):
                portfolio[p] = [
                    simulate_portfolio(
                        buckets[cfg["name"]][p], leverage_cap=1,
                        fee_multiplier=fee, risk_per_trade=risk,
                        max_open_positions=max_open, base_round_trip_cost=BASE_COST,
                    )
                    for fee in (1.0, 1.5, 2.0)
                    for risk in (0.0025, 0.005)
                    for max_open in (1, 2)
                ]
        worst_pf = min(_pf(period_report[p]) for p in period_report)
        reports.append({
            "config": cfg,
            "periods": period_report,
            "positive_coins": positive_coins,
            "gates": gates,
            "passes_robustness_gate": passes,
            "worst_period_profit_factor": round(worst_pf, 3),
            "portfolio_scenarios": portfolio,
            "per_coin": per_coin[cfg["name"]],
        })

    reports.sort(
        key=lambda x: (
            x["passes_robustness_gate"],
            x["worst_period_profit_factor"],
            min(x["positive_coins"].values()),
            x["periods"]["validation"]["total_r_non_portfolio"],
        ),
        reverse=True,
    )
    return {
        "source": "Binance USD-M public archive snapshot",
        "method": "54 predeclared configurations: LONG/SHORT x 3 RSI bands x 3 ADX thresholds x 3 ATR stop distances",
        "split": "Chronological 60/20/20 per symbol; 60% train split into early/late halves; validation is 20%; final 20% holdout not loaded or scored",
        "execution": "Existing conservative OHLC backtest engine; next two H1 bars entry; stop-first same-bar ambiguity; 0.12% round-trip costs; 3R target; 16-bar cooldown",
        "selection_gate": "Each of train-early, train-late, validation requires >=30 trades (validation >=20), positive net R, PF>=1.05 and >=5 of 11 coins positive. No holdout data used.",
        "symbols_tested": tested,
        "holdout_scored": False,
        "configurations": reports,
        "limitations": [
            "This is a finite parameter sweep and can still overfit the development sample.",
            "Funding, depth, partial fills, exchange liquidation tiers and intrabar mark-to-market portfolio drawdown are not modeled.",
            "Portfolio drawdown is realized-close only.",
            "A candidate passing this gate still requires a separate untouched forward/demo observation period before production use.",
        ],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-candles-15m.json.gz")
    parser.add_argument("--output", default="binance-h1-sweep-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = collect(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("symbols_tested", report["symbols_tested"])
    print("passing_candidates", sum(x["passes_robustness_gate"] for x in report["configurations"]))
    for row in report["configurations"][:10]:
        print(json.dumps({
            "name": row["config"]["name"],
            "pass": row["passes_robustness_gate"],
            "worst_pf": row["worst_period_profit_factor"],
            "positive_coins": row["positive_coins"],
            "train_early": row["periods"]["train_early"],
            "train_late": row["periods"]["train_late"],
            "validation": row["periods"]["validation"],
        }, ensure_ascii=False))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
