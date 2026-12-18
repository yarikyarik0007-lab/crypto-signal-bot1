"""Research-only H4 regime attribution for frozen H1 LONG/SHORT candidates.

This is diagnostic, not a parameter optimizer. It scores train/validation only;
the chronological holdout is deliberately never read for trade outcomes.
"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import defaultdict
from pathlib import Path

from research_strategy_1h import (
    H1_MS, WARMUP_BARS, aggregate_closed_1h, chronological_split,
    prepare_indicators, backtest_symbol as backtest_short, metrics,
)
from research_strategy_1h_long import backtest_symbol as backtest_long

H4_MS = 4 * H1_MS
REGIMES = ("H4_UP_TREND", "H4_DOWN_TREND", "H4_SIDEWAYS", "H4_UNAVAILABLE")


def aggregate_closed_4h(hourly):
    """Aggregate only complete, UTC-aligned groups of four consecutive H1 bars."""
    groups = defaultdict(list)
    for row in hourly:
        stamp = int(row["t"])
        groups[(stamp // H4_MS) * H4_MS].append(row)
    result = []
    for start, rows in sorted(groups.items()):
        rows.sort(key=lambda row: int(row["t"]))
        expected = [start + i * H1_MS for i in range(4)]
        if [int(row["t"]) for row in rows] != expected:
            continue
        result.append({
            "t": start,
            "o": float(rows[0]["o"]),
            "h": max(float(row["h"]) for row in rows),
            "l": min(float(row["l"]) for row in rows),
            "c": float(rows[-1]["c"]),
            "v": sum(float(row["v"]) for row in rows),
        })
    return result


def classify_regime(ema50, ema200, adx, *, adx_floor=18.0):
    """Classify a completed H4 candle; missing values are never guessed."""
    if ema50 is None or ema200 is None or adx is None:
        return "H4_UNAVAILABLE"
    if float(adx) < adx_floor:
        return "H4_SIDEWAYS"
    if float(ema50) > float(ema200):
        return "H4_UP_TREND"
    if float(ema50) < float(ema200):
        return "H4_DOWN_TREND"
    return "H4_SIDEWAYS"


def latest_completed_h4_open(signal_time):
    """Open timestamp of the last H4 bar fully closed by the H1 signal close."""
    h1_close = int(signal_time) + H1_MS
    return ((h1_close // H4_MS) * H4_MS) - H4_MS


def _attach_regime(trades, hourly, h4_rows, h4_indicators):
    by_time = {int(row["t"]): i for i, row in enumerate(h4_rows)}
    attached = []
    for trade in trades:
        # The H1 signal is known at its close. Use only the most recent H4
        # candle that was fully closed by that moment (no partial H4 candle).
        h4_open = latest_completed_h4_open(trade["signal_time"])
        index = by_time.get(h4_open)
        if index is None:
            regime = "H4_UNAVAILABLE"
        else:
            regime = classify_regime(
                h4_indicators["ema50"][index],
                h4_indicators["ema200"][index],
                h4_indicators["adx"][index],
            )
        item = dict(trade)
        item["h4_regime"] = regime
        attached.append(item)
    return attached


def build_report(snapshot):
    report = {
        "source": "Binance USD-M public archive snapshot",
        "purpose": "H4 regime attribution for frozen H1 candidates; diagnostic only, no parameter search",
        "regime_definition": "Completed H4 candle at H1 signal close; ADX<18=sideways, otherwise EMA50>EMA200=up, EMA50<EMA200=down",
        "holdout": "NOT SCORED; not loaded into outcome analysis",
        "periods": {},
    }
    for period in ("train", "validation"):
        report["periods"][period] = {}
        for direction, runner in (("SHORT", backtest_short), ("LONG", backtest_long)):
            all_trades = []
            for coin, m15_rows in snapshot.items():
                hourly = aggregate_closed_1h(m15_rows)
                if len(hourly) < WARMUP_BARS + 100:
                    continue
                train_end, validation_end = chronological_split(hourly)
                if period == "train":
                    start, end = WARMUP_BARS, train_end
                else:
                    start, end = train_end, validation_end
                trades = runner(coin, hourly, start_index=start, end_index=end)
                h4_rows = aggregate_closed_4h(hourly)
                h4_indicators = prepare_indicators(h4_rows)
                all_trades.extend(_attach_regime(trades, hourly, h4_rows, h4_indicators))

            buckets = {}
            for regime in REGIMES:
                selected = [trade for trade in all_trades if trade["h4_regime"] == regime]
                if selected:
                    buckets[regime] = metrics(selected, 1.0)
            report["periods"][period][direction] = {
                "all_trades": metrics(all_trades, 1.0),
                "regime_buckets": buckets,
                "regime_coverage_pct": round(
                    100.0 * sum(t["h4_regime"] != "H4_UNAVAILABLE" for t in all_trades)
                    / len(all_trades), 2
                ) if all_trades else None,
            }
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-candles-15m.json.gz")
    parser.add_argument("--output", default="binance-h4-regime-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = build_report(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["periods"], ensure_ascii=False, indent=2))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
