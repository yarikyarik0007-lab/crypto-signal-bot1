"""Shared-equity portfolio simulation for the frozen H1 research candidate.

Leverage is a notional/margin ceiling, not a PnL multiplier. Research only.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path

from research_strategy_1h import (
    CANDIDATE, WARMUP_BARS, aggregate_closed_1h, backtest_symbol,
    chronological_split,
)

INITIAL_EQUITY = 1_000.0
RISK_PER_TRADE = 0.005
MAX_OPEN_POSITIONS = 2
LEVERAGE_CAPS = (1, 2, 3, 5)
FEE_STRESS_MULTIPLIERS = (1.0, 1.5, 2.0)


def _positive(value, label):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be finite and positive")
    return value


def simulate_portfolio(
    trades, *, leverage_cap, fee_multiplier=1.0,
    initial_equity=INITIAL_EQUITY, risk_per_trade=RISK_PER_TRADE,
    max_open_positions=MAX_OPEN_POSITIONS,
    base_round_trip_cost=CANDIDATE["fee_rate_round_trip"],
):
    """Simulate shared equity and margin using a conservative trade ledger.

    Trade R is already net of base_round_trip_cost. Fee stress reconstructs
    gross R, then deducts the stressed notional-based round-trip cost.
    Drawdown is realized-close only; no intrabar MTM is invented.
    """
    if leverage_cap not in LEVERAGE_CAPS:
        raise ValueError(f"leverage_cap must be one of {LEVERAGE_CAPS}")
    if not math.isfinite(fee_multiplier) or fee_multiplier < 1:
        raise ValueError("fee_multiplier must be finite and >= 1")
    initial_equity = _positive(initial_equity, "initial_equity")
    risk_per_trade = _positive(risk_per_trade, "risk_per_trade")
    if risk_per_trade > 0.02:
        raise ValueError("risk_per_trade above 2% is not allowed")
    if max_open_positions < 1:
        raise ValueError("max_open_positions must be >= 1")

    ordered = sorted(trades, key=lambda x: (int(x["entry_time"]), str(x["coin"])))
    equity = peak = initial_equity
    max_dd = 0.0
    active, closed = [], []
    skipped_capacity = skipped_margin = 0
    max_seen_open = 0
    max_margin_ratio = 0.0

    def close_due(timestamp):
        nonlocal equity, peak, max_dd, active
        due = [p for p in active if p["exit_time"] <= timestamp]
        for position in sorted(due, key=lambda x: (x["exit_time"], x["coin"])):
            equity += position["pnl_usdt"]
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)
            closed.append(position)
            active.remove(position)

    for trade in ordered:
        entry_time = int(trade["entry_time"])
        close_due(entry_time)
        if equity <= 0:
            skipped_capacity += 1
            continue
        if len(active) >= max_open_positions:
            skipped_capacity += 1
            continue

        entry = _positive(trade["entry"], "entry")
        stop = _positive(trade["stop"], "stop")
        risk_distance = abs(stop - entry)
        if risk_distance <= 0:
            skipped_capacity += 1
            continue

        risk_budget = equity * risk_per_trade
        quantity = risk_budget / risk_distance
        notional = quantity * entry
        margin_required = notional / leverage_cap
        margin_used = sum(p["margin_usdt"] for p in active)
        gross_notional = sum(p["notional_usdt"] for p in active)
        if (margin_required > equity - margin_used + 1e-9
                or gross_notional + notional > equity * leverage_cap + 1e-9):
            skipped_margin += 1
            continue

        net_r_base = float(trade["r"])
        base_fee_r = base_round_trip_cost * entry / risk_distance
        gross_r = net_r_base + base_fee_r
        net_r = gross_r - base_round_trip_cost * fee_multiplier * entry / risk_distance
        position = {
            "coin": str(trade["coin"]),
            "entry_time": entry_time,
            "exit_time": int(trade["exit_time"]),
            "pnl_usdt": net_r * risk_budget,
            "notional_usdt": notional,
            "margin_usdt": margin_required,
            "net_r": net_r,
            "open_positions_after_entry": len(active) + 1,
        }
        active.append(position)
        max_seen_open = max(max_seen_open, len(active))
        max_margin_ratio = max(max_margin_ratio, (margin_used + margin_required) / equity)

    close_due(2**63 - 1)
    pnls = [p["pnl_usdt"] for p in closed]
    gains = sum(x for x in pnls if x > 0)
    losses = -sum(x for x in pnls if x < 0)
    return {
        "leverage_cap": leverage_cap,
        "fee_stress_multiplier": fee_multiplier,
        "cost_assumption": f"{base_round_trip_cost * fee_multiplier * 100:.3f}% round-trip (approximation)",
        "risk_per_trade_pct": round(risk_per_trade * 100, 3),
        "max_open_positions_limit": max_open_positions,
        "max_concurrent_positions_observed": max_seen_open,
        "trades_closed": len(closed),
        "trades_skipped_capacity": skipped_capacity,
        "trades_skipped_margin": skipped_margin,
        "win_rate_pct": round(sum(x > 0 for x in pnls) / len(pnls) * 100, 2) if pnls else None,
        "profit_factor": round(gains / losses, 3) if losses else ("infinity" if gains else None),
        "initial_equity_usdt": round(initial_equity, 2),
        "final_equity_usdt": round(equity, 2),
        "net_pnl_usdt": round(equity - initial_equity, 2),
        "return_pct": round((equity / initial_equity - 1) * 100, 2),
        "max_realized_drawdown_usdt": round(max_dd, 2),
        "max_realized_drawdown_pct_of_peak": round(max_dd / peak * 100, 2) if peak else None,
        "max_margin_used_pct_of_equity": round(max_margin_ratio * 100, 2),
        "drawdown_note": "Realized-close drawdown only; intrabar mark-to-market drawdown is unavailable in this trade-ledger simulation.",
        "liquidation_note": "Exchange-specific maintenance margin and liquidation tiers are not modeled; this is not a liquidation certification.",
    }


def collect_period_trades(snapshot, period):
    collected = []
    for coin, rows in snapshot.items():
        hourly = aggregate_closed_1h(rows)
        if len(hourly) < WARMUP_BARS + 100:
            continue
        train_end, validation_end = chronological_split(hourly)
        if period == "train":
            start, end = WARMUP_BARS, train_end
        elif period == "validation":
            start, end = train_end, validation_end
        else:
            raise ValueError("Only train and validation are allowed; holdout stays untouched")
        collected.extend(backtest_symbol(coin, hourly, start_index=start, end_index=end))
    return collected


def build_report(snapshot):
    report = {
        "candidate": CANDIDATE["name"],
        "method": {
            "initial_equity_usdt": INITIAL_EQUITY,
            "position_sizing": "0.5% of current shared equity at stop distance",
            "max_concurrent_positions": MAX_OPEN_POSITIONS,
            "leverage_values": list(LEVERAGE_CAPS),
            "leverage_semantics": "maximum notional/margin capacity, not a PnL multiplier",
            "portfolio_constraints": "shared equity, shared margin, max two positions, gross notional <= equity x leverage cap",
            "base_cost": "0.12% round trip from frozen strategy; stressed at 1.0x, 1.5x and 2.0x",
            "excluded": ["maintenance-margin/liquidation tiers", "intrabar portfolio MTM drawdown", "historical funding rates", "order-book depth and partial fills"],
            "holdout": "NOT SCORED; reserved for independent future validation",
        },
        "periods": {},
    }
    for period in ("train", "validation"):
        trades = collect_period_trades(snapshot, period)
        report["periods"][period] = {
            "candidate_trades_before_portfolio_constraints": len(trades),
            "scenarios": [
                simulate_portfolio(trades, leverage_cap=lev, fee_multiplier=fee)
                for fee in FEE_STRESS_MULTIPLIERS
                for lev in LEVERAGE_CAPS
            ],
        }
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="backtest-candles.json.gz")
    parser.add_argument("--output", default="portfolio-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = build_report(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for period, data in report["periods"].items():
        print(f"{period}: {data['candidate_trades_before_portfolio_constraints']} candidate trades")
        for scenario in data["scenarios"]:
            print(json.dumps({k: scenario[k] for k in (
                "leverage_cap", "fee_stress_multiplier", "trades_closed",
                "trades_skipped_capacity", "trades_skipped_margin", "return_pct",
                "max_realized_drawdown_pct_of_peak", "profit_factor",
                "max_concurrent_positions_observed", "max_margin_used_pct_of_equity",
            )}, ensure_ascii=False))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
