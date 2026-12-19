"""Predeclared H1 RSI(2) mean-reversion study on frozen 3-year Binance USD-M data.

Research only. Entry at next H1 open, stop-first OHLC handling, EMA5 reversion exit,
24-bar time stop, funding proxy, 0.12% round-trip costs. Per-symbol chronological
60/20/20; train split into early/late; final 20% is not scored.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import json
import math
from pathlib import Path

M15_MS = 900_000
H1_MS = 3_600_000
DAY_MS = 86_400_000
FEE_RATE = 0.0012
WARMUP = 1000
MAX_HOLD = 24
COOLDOWN_H1 = 4
MIN_TRADES = 30

VARIANTS = ("rsi2_long_uptrend", "rsi2_symmetric_trend", "rsi2_symmetric_unfiltered")


def aggregate_h1(candles):
    groups = {}
    for c in candles:
        groups.setdefault(int(c["t"]) // H1_MS, []).append(c)
    out = []
    for key, rows in sorted(groups.items()):
        if len(rows) != 4:
            continue
        rows.sort(key=lambda x: x["t"])
        expected = [key * H1_MS + i * M15_MS for i in range(4)]
        if [int(x["t"]) for x in rows] != expected:
            continue
        out.append({
            "t": key * H1_MS, "o": rows[0]["o"],
            "h": max(x["h"] for x in rows), "l": min(x["l"] for x in rows),
            "c": rows[-1]["c"], "v": sum(x["v"] for x in rows),
        })
    return out


def ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    value = sum(values[:period]) / period
    for x in values[period:]:
        value += alpha * (x - value)
    return value


def rsi2(values):
    if len(values) < 3:
        return None
    changes = [values[-2] - values[-3], values[-1] - values[-2]]
    gains = sum(max(x, 0.0) for x in changes) / 2.0
    losses = sum(max(-x, 0.0) for x in changes) / 2.0
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    if gains == 0:
        return 0.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


def atr(rows, period=14):
    if len(rows) < period + 1:
        return None
    trs = []
    for i in range(1, len(rows)):
        cur, prev = rows[i], rows[i - 1]
        trs.append(max(cur["h"] - cur["l"], abs(cur["h"] - prev["c"]), abs(cur["l"] - prev["c"])))
    value = sum(trs[:period]) / period
    for x in trs[period:]:
        value = (value * (period - 1) + x) / period
    return value



def ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    value = sum(values[:period]) / period
    out[period - 1] = value
    alpha = 2.0 / (period + 1)
    for i in range(period, len(values)):
        value += alpha * (values[i] - value)
        out[i] = value
    return out


def rsi2_series(values):
    out = [None] * len(values)
    for i in range(2, len(values)):
        changes = (values[i - 1] - values[i - 2], values[i] - values[i - 1])
        gains = sum(max(x, 0.0) for x in changes) / 2.0
        losses = sum(max(-x, 0.0) for x in changes) / 2.0
        if losses == 0:
            out[i] = 100.0 if gains > 0 else 50.0
        elif gains == 0:
            out[i] = 0.0
        else:
            out[i] = 100.0 - 100.0 / (1.0 + gains / losses)
    return out


def atr_series(rows, period=14):
    out = [None] * len(rows)
    tr = [None] * len(rows)
    for i in range(1, len(rows)):
        cur, prev = rows[i], rows[i - 1]
        tr[i] = max(cur["h"] - cur["l"], abs(cur["h"] - prev["c"]), abs(cur["l"] - prev["c"]))
    if len(rows) <= period:
        return out
    value = sum(tr[1:period + 1]) / period
    out[period] = value
    for i in range(period + 1, len(rows)):
        value = (value * (period - 1) + tr[i]) / period
        out[i] = value
    return out


def prepare_indicators(rows):
    closes = [float(x["c"]) for x in rows]
    return {
        "ema5": ema_series(closes, 5),
        "ema200": ema_series(closes, 200),
        "rsi2": rsi2_series(closes),
        "atr14": atr_series(rows, 14),
    }

def signal_at(rows, i, variant, indicators):
    if i < WARMUP:
        return None
    cur = rows[i]
    r = indicators["rsi2"][i]
    fast = indicators["ema5"][i]
    slow = indicators["ema200"][i]
    a = indicators["atr14"][i]
    if r is None or fast is None or slow is None or not a or a <= 0:
        return None
    long_ok = r <= 5.0 and cur["c"] < fast
    short_ok = r >= 95.0 and cur["c"] > fast
    if variant == "rsi2_long_uptrend":
        direction = 1 if long_ok and cur["c"] > slow else None
    elif variant == "rsi2_symmetric_trend":
        direction = 1 if long_ok and cur["c"] > slow else (-1 if short_ok and cur["c"] < slow else None)
    elif variant == "rsi2_symmetric_unfiltered":
        direction = 1 if long_ok else (-1 if short_ok else None)
    else:
        raise ValueError(variant)
    if direction is None:
        return None
    stop_distance = 2.0 * a
    if not 0.002 <= stop_distance / cur["c"] <= 0.05:
        return None
    return {"direction": direction, "atr": a, "stop_distance": stop_distance, "signal_close": cur["c"]}


def funding_r(entry_time, exit_time, direction, entry, stop, events, event_times, m15_rows, m15_close_times):
    risk = abs(entry - stop)
    if risk <= 0:
        return 0.0
    sign = 1 if direction == 1 else -1
    total = 0.0
    lo, hi = bisect.bisect_left(event_times, entry_time), bisect.bisect_left(event_times, exit_time)
    for ev in events[lo:hi]:
        idx = bisect.bisect_right(m15_close_times, int(ev["t"])) - 1
        if idx >= 0:
            mark_proxy = float(m15_rows[idx]["c"])
            total += (-sign * float(ev["rate"]) * mark_proxy) / risk
    return total


def simulate(rows, m15_rows, coin, events, variant, indicators, start, end):
    trades, unresolved, skipped_gap = [], 0, 0
    m15_close_times = [int(x["t"]) + M15_MS for x in m15_rows]
    event_times = [int(x["t"]) for x in events]
    i = max(start, WARMUP)
    while i < end - 2:
        sig = signal_at(rows, i, variant, indicators)
        if sig is None:
            i += 1
            continue
        entry_bar = rows[i + 1]
        direction = sig["direction"]
        if (float(entry_bar["o"]) - float(sig["signal_close"])) * direction < -0.25 * sig["atr"]:
            skipped_gap += 1
            i += 1
            continue
        entry = float(entry_bar["o"])
        stop = entry - direction * float(sig["stop_distance"])
        exit_idx = None
        exit_price = None
        exit_reason = None
        last_j = min(end - 2, i + MAX_HOLD)
        for j in range(i + 1, last_j + 1):
            bar = rows[j]
            hit_stop = bar["l"] <= stop if direction == 1 else bar["h"] >= stop
            if hit_stop:
                gap_stop = float(bar["o"]) < stop if direction == 1 else float(bar["o"]) > stop
                exit_idx, exit_price, exit_reason = j, (float(bar["o"]) if gap_stop else stop), "STOP_GAP" if gap_stop else "STOP"
                break
            ema5 = indicators["ema5"][j]
            reverted = (bar["c"] >= ema5) if direction == 1 else (bar["c"] <= ema5)
            timed_out = j - i >= MAX_HOLD
            if reverted or timed_out:
                exit_idx, exit_price, exit_reason = j + 1, float(rows[j + 1]["o"]), "EMA5_EXIT" if reverted else "TIME"
                break
        if exit_idx is None or exit_idx >= end:
            unresolved += 1
            break
        gross_r = ((exit_price - entry) * direction) / abs(entry - stop)
        fee_r = FEE_RATE * entry / abs(entry - stop)
        entry_time = int(entry_bar["t"])
        exit_time = int(rows[exit_idx]["t"])
        f_r = funding_r(entry_time, exit_time, direction, entry, stop, events, event_times, m15_rows, m15_close_times)
        net_r = gross_r - fee_r + f_r
        trades.append({
            "coin": coin, "direction": "LONG" if direction == 1 else "SHORT",
            "entry_time": entry_time, "exit_time": exit_time,
            "entry": round(entry, 8), "stop": round(stop, 8), "exit": round(exit_price, 8),
            "exit_reason": exit_reason, "gross_r": round(gross_r, 5),
            "fee_r": round(fee_r, 5), "funding_proxy_r": round(f_r, 5), "r": round(net_r, 5),
        })
        i = exit_idx + COOLDOWN_H1
    return trades, unresolved, skipped_gap


def summarize(trades, days, unresolved, skipped_gap):
    rows = sorted(trades, key=lambda x: (x["entry_time"], x["coin"]))
    values = [float(x["r"]) for x in rows]
    gains = sum(x for x in values if x > 0)
    losses = -sum(x for x in values if x < 0)
    pf = gains / losses if losses else (None if not gains else "infinity")
    equity = peak = dd = 0.0
    by_coin, by_dir = {}, {"LONG": [], "SHORT": []}
    for trade in rows:
        value = float(trade["r"])
        equity += value
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
        by_coin[trade["coin"]] = by_coin.get(trade["coin"], 0.0) + value
        by_dir[trade["direction"]].append(value)
    report = {
        "trades": len(rows), "win_rate_pct": round(sum(x > 0 for x in values) / len(values) * 100, 2) if values else None,
        "profit_factor": round(pf, 3) if isinstance(pf, (int, float)) else pf,
        "total_r": round(sum(values), 2), "avg_r": round(sum(values) / len(values), 4) if values else None,
        "max_drawdown_trade_sequence_r": round(dd, 2),
        "signals_per_day": round(len(rows) / days, 3) if days else None,
        "positive_coins": sum(x > 0 for x in by_coin.values()), "coins_with_trades": len(by_coin),
        "long_trades": len(by_dir["LONG"]), "long_net_r": round(sum(by_dir["LONG"]), 2),
        "short_trades": len(by_dir["SHORT"]), "short_net_r": round(sum(by_dir["SHORT"]), 2),
        "ema5_exits": sum(x["exit_reason"] == "EMA5_EXIT" for x in rows),
        "stop_exits": sum(x["exit_reason"] in ("STOP", "STOP_GAP") for x in rows),
        "time_exits": sum(x["exit_reason"] == "TIME" for x in rows),
        "unresolved": unresolved, "skipped_gap": skipped_gap,
        "robustness_gate": len(rows) >= MIN_TRADES and isinstance(pf, (int, float)) and pf >= 1.05
            and sum(values) > 0 and sum(x > 0 for x in by_coin.values()) >= 4,
    }
    return report


def run_snapshot(snapshot):
    results = {}
    for variant in VARIANTS:
        periods = {name: {"trades": [], "unresolved": 0, "skipped_gap": 0, "days": None}
                   for name in ("train_early", "train_late", "validation")}
        coin_reports = {}
        for coin, m15 in snapshot["candles"].items():
            h1 = aggregate_h1(m15)
            if len(h1) < 5_000:
                continue
            n = len(h1)
            train_end, validation_end = int(n * 0.6), int(n * 0.8)
            train_mid = WARMUP + (train_end - WARMUP) // 2
            cuts = {"train_early": (WARMUP, train_mid), "train_late": (train_mid, train_end),
                    "validation": (train_end, validation_end)}
            events = snapshot.get("funding", {}).get(coin, [])
            indicators = prepare_indicators(h1)
            coin_reports[coin] = {}
            for name, (start, end) in cuts.items():
                days = max(1 / 24, (h1[end - 1]["t"] - h1[start]["t"] + H1_MS) / DAY_MS)
                trades, unresolved, skipped = simulate(h1, m15, coin, events, variant, indicators, start, end)
                periods[name]["trades"].extend(trades)
                periods[name]["unresolved"] += unresolved
                periods[name]["skipped_gap"] += skipped
                periods[name]["days"] = days if periods[name]["days"] is None else min(periods[name]["days"], days)
                coin_reports[coin][name] = summarize(trades, days, unresolved, skipped)
        for bucket in periods.values():
            bucket["summary"] = summarize(bucket["trades"], bucket["days"] or 1.0,
                                          bucket["unresolved"], bucket["skipped_gap"])
            del bucket["trades"]
        results[variant] = {
            "periods": {name: value["summary"] for name, value in periods.items()},
            "coins": coin_reports,
            "passes_train_and_validation": all(periods[p]["summary"]["robustness_gate"]
                                               for p in ("train_early", "train_late", "validation")),
        }
    return {
        "source": "Binance USD-M official public archive; three-year M15 klines aggregated to complete H1 bars",
        "symbols": sorted(snapshot["candles"]),
        "split": "Per-symbol chronological 60/20/20; train split into early/late; final 20% untouched and not scored",
        "variants": {
            "rsi2_long_uptrend": "LONG only: RSI(2)<=5, close below EMA(5), close above EMA(200); stop 2 ATR(14); exit on close back above EMA(5), or 24 H1 bars.",
            "rsi2_symmetric_trend": "LONG rule above and mirrored SHORT: RSI(2)>=95, close above EMA(5), close below EMA(200); stop 2 ATR(14); EMA(5) reversion exit or 24 bars.",
            "rsi2_symmetric_unfiltered": "Same RSI(2)/EMA(5) entries in both directions without EMA(200) regime filter; stop 2 ATR(14); EMA(5) reversion exit or 24 bars.",
        },
        "execution": "Entry next H1 open; skip adverse gap >0.25 ATR; stop-first OHLC; exit condition at close filled next H1 open; 24-bar time stop; 0.12% round-trip fee/slippage; approximate funding cashflow.",
        "limitations": [
            "Funding cashflow uses last fully closed M15 trade-price close as mark proxy, not exact settlement mark.",
            "No shared-equity portfolio, correlation/concurrency cap, depth, partial fills, market impact or intrabar MTM drawdown.",
            "Trade-sequence drawdown is not portfolio equity drawdown.",
            "Final 20% holdout is untouched and not scored.",
            "Three predeclared variants are compared; no multiple-testing correction is applied.",
        ],
        "holdout_scored": False, "strategies": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output", default="binance-h1-rsi2-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    result = run_snapshot(snapshot)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v["periods"] for k, v in result["strategies"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
