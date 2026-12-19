"""Three-year audit of the frozen production M15 zone/Fibonacci/volume strategy.

The exact production rules are copied from strategy.py at the branch base:
H1 EMA trend, M15 reaction at a recent pivot/Fibonacci 0.5/0.618 level,
1.2x volume expansion, 2-of-3 RSI/MACD/POC confirmations, ATR stop, 2R target.
Only the explicitly named ablations change one filter at a time.
The final chronological 20% is not loaded into any scoring window.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import json
from pathlib import Path

M15_MS = 900_000
H1_MS = 3_600_000
WARMUP = 400
FEE_RATE = 0.0012
COOLDOWN_BARS = 16


VARIANTS = (
    {"name": "production_exact", "volume_mult": 1.2, "use_fib": True, "min_confirmations": 2},
    {"name": "without_fibonacci", "volume_mult": 1.2, "use_fib": False, "min_confirmations": 2},
    {"name": "volume_1_5x", "volume_mult": 1.5, "use_fib": True, "min_confirmations": 2},
    {"name": "all_3_confirmations", "volume_mult": 1.2, "use_fib": True, "min_confirmations": 3},
)


def ema(values, period):
    if len(values) < period:
        return None
    result = sum(values[:period]) / period
    multiplier = 2 / (period + 1)
    for value in values[period:]:
        result = (value - result) * multiplier + result
    return result


def rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(value, 0.0) for value in changes]
    losses = [max(-value, 0.0) for value in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    return round(100 - (100 / (1 + avg_gain / avg_loss)), 1)


def ema_series(values, period):
    if len(values) < period:
        return []
    series = [sum(values[:period]) / period]
    multiplier = 2 / (period + 1)
    for price in values[period:]:
        series.append((price - series[-1]) * multiplier + series[-1])
    return series


def macd(closes, fast=12, slow=26, signal=9):
    if len(closes) < slow + signal:
        return None
    fast_line, slow_line = ema_series(closes, fast), ema_series(closes, slow)
    offset = len(fast_line) - len(slow_line)
    macd_line = [fast_line[i + offset] - slow_line[i] for i in range(len(slow_line))]
    if len(macd_line) < signal:
        return None
    signal_line = ema_series(macd_line, signal)
    value = macd_line[-1]
    return {"hist": value - signal_line[-1]}


def atr(candles, period=14):
    if len(candles) < period + 1:
        return None
    true_ranges = []
    for i in range(1, len(candles)):
        current, previous = candles[i], candles[i - 1]
        true_ranges.append(max(
            current["h"] - current["l"],
            abs(current["h"] - previous["c"]),
            abs(current["l"] - previous["c"]),
        ))
    value = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        value = (value * (period - 1) + tr) / period
    return value


def closed_h1_closes(candles):
    groups = {}
    for candle in candles:
        groups.setdefault(int(candle["t"]) // H1_MS, []).append(candle)
    return [rows[-1]["c"] for rows in groups.values() if len(rows) == 4]


def evaluate(candles, config):
    """Pure signal evaluation on a rolling window ending at the signal candle."""
    if len(candles) < WARMUP:
        return None
    signal, previous = candles[-1], candles[-61:-3]
    average_volume = sum(row["v"] for row in candles[-21:-1]) / 20
    if not average_volume or signal["v"] < average_volume * config["volume_mult"]:
        return None

    h1 = closed_h1_closes(candles)
    if len(h1) < 50:
        return None
    fast, slow = ema(h1, 20), ema(h1, 50)
    if fast > slow and h1[-1] > slow and signal["c"] > signal["o"]:
        direction_sign = 1
    elif fast < slow and h1[-1] < slow and signal["c"] < signal["o"]:
        direction_sign = -1
    else:
        return None

    high_index = max(range(len(previous)), key=lambda i: previous[i]["h"])
    low_index = min(range(len(previous)), key=lambda i: previous[i]["l"])
    swing_high, swing_low = previous[high_index]["h"], previous[low_index]["l"]

    levels = []
    for i in range(2, len(previous) - 2):
        segment = previous[i - 2:i + 3]
        if previous[i]["h"] == max(row["h"] for row in segment):
            levels.append(previous[i]["h"])
        if previous[i]["l"] == min(row["l"] for row in segment):
            levels.append(previous[i]["l"])

    fib_levels = []
    if config["use_fib"] and ((direction_sign == 1 and low_index < high_index)
                              or (direction_sign == -1 and high_index < low_index)):
        base = swing_high if direction_sign == 1 else swing_low
        fib_levels = [
            {"ratio": ratio, "price": base - direction_sign * (swing_high - swing_low) * ratio}
            for ratio in (0.5, 0.618)
        ]
        levels.extend(item["price"] for item in fib_levels)

    touch = signal["l"] if direction_sign == 1 else signal["h"]
    hits = [
        level for level in levels
        if (touch - level) * direction_sign <= level * 0.002
        and (signal["c"] - level) * direction_sign > 0
        and abs(touch - level) <= level * 0.004
    ]
    if not hits:
        return None
    level = min(hits, key=lambda value: abs(touch - value))

    closes = [row["c"] for row in candles[-200:]]
    current_rsi = rsi(closes)
    current_macd, previous_macd = macd(closes), macd(closes[:-1])
    volume_profile = {}
    lows = min(row["l"] for row in candles[-100:])
    highs = max(row["h"] for row in candles[-100:])
    step = (highs - lows) / 40 or 1
    for row in candles[-100:]:
        bucket = int((row["c"] - lows) / step)
        volume_profile[bucket] = volume_profile.get(bucket, 0) + row["v"]
    poc = lows + (max(volume_profile, key=volume_profile.get) + 0.5) * step

    confirmations = [
        (45 <= current_rsi <= 68) if direction_sign == 1 else (32 <= current_rsi <= 55),
        (current_macd["hist"] - previous_macd["hist"]) * direction_sign > 0,
        abs(poc - level) <= level * 0.005,
    ]
    if sum(confirmations) < config["min_confirmations"]:
        return None

    price = signal["c"]
    current_atr = atr(candles[-100:])
    distance = max(1.2 * current_atr, (price - touch) * direction_sign + 0.2 * current_atr)
    if not 0.003 <= distance / price <= 0.03:
        return None

    return {
        "direction": "LONG" if direction_sign == 1 else "SHORT",
        "entry": price,
        "stop": price - direction_sign * distance,
        "target": price + direction_sign * distance * 2,
        "zone_level": level,
        "swing_high": swing_high,
        "swing_low": swing_low,
        "fib_levels": fib_levels,
    }


def funding_adjustment_r(trade, events, event_times, mark_proxy):
    entry_time, exit_time = int(trade["entry_time"]), int(trade["exit_time"])
    risk_distance = abs(float(trade["entry"]) - float(trade["stop"]))
    if risk_distance <= 0:
        return 0.0
    close_times, closes = mark_proxy
    sign = 1.0 if trade["direction"] == "LONG" else -1.0
    total = 0.0
    first = bisect.bisect_left(event_times, entry_time)
    last = bisect.bisect_right(event_times, exit_time)
    for event in events[first:last]:
        stamp = int(event["t"])
        index = bisect.bisect_right(close_times, stamp) - 1
        if index >= 0:
            total += (-sign * float(event["rate"]) * closes[index]) / risk_distance
    return total


def simulate_period(coin, candles, events, event_times, mark_proxy, start, end, config):
    trades = []
    unresolved = 0
    i = max(start, WARMUP)
    while i < end - 1:
        window = candles[max(0, i - WARMUP + 1):i + 1]
        signal = evaluate(window, config)
        if signal is None:
            i += 1
            continue

        entry, stop, target = signal["entry"], signal["stop"], signal["target"]
        risk = abs(entry - stop)
        if risk <= 0:
            i += 1
            continue

        exit_index = None
        gross_r = None
        exit_price = None
        for j in range(i + 1, end):
            candle = candles[j]
            if signal["direction"] == "LONG":
                hit_stop, hit_target = candle["l"] <= stop, candle["h"] >= target
            else:
                hit_stop, hit_target = candle["h"] >= stop, candle["l"] <= target
            if hit_stop or hit_target:
                # Conservative stop-first rule if both levels are touched in one M15 candle.
                if hit_stop:
                    gross_r, exit_price = -1.0, stop
                else:
                    gross_r, exit_price = 2.0, target
                exit_index = j
                break

        if exit_index is None:
            unresolved += 1
            break

        fee_r = FEE_RATE * entry / risk
        net_r = gross_r - fee_r
        entry_time = int(candles[i]["t"]) + M15_MS
        exit_time = int(candles[exit_index]["t"]) + M15_MS
        trade = {
            "coin": coin,
            "direction": signal["direction"],
            "entry": entry,
            "stop": stop,
            "target": target,
            "exit_price": exit_price,
            "entry_time": entry_time,
            "exit_time": exit_time,
            "r_before_funding": net_r,
            "r": net_r,
        }
        funding_r = funding_adjustment_r(trade, events, event_times, mark_proxy)
        trade["funding_proxy_r"] = funding_r
        trade["r"] = net_r + funding_r
        trades.append(trade)
        i = exit_index + COOLDOWN_BARS

    return trades, unresolved


def summarize(trades, period_days, unresolved, min_trades=30):
    ordered = sorted(trades, key=lambda row: (row["entry_time"], row["coin"]))
    values = [float(row["r"]) for row in ordered]
    before = [float(row["r_before_funding"]) for row in ordered]
    funding = [float(row["funding_proxy_r"]) for row in ordered]
    wins = sum(value for value in values if value > 0)
    losses = -sum(value for value in values if value < 0)
    equity = peak = max_dd = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    per_coin = {}
    for coin in {row["coin"] for row in ordered}:
        per_coin[coin] = sum(float(row["r"]) for row in ordered if row["coin"] == coin)
    pf = wins / losses if losses else (None if not wins else "infinity")
    report = {
        "trades": len(ordered),
        "unresolved_at_period_end": unresolved,
        "win_rate_pct": round(sum(value > 0 for value in values) / len(values) * 100, 2) if values else None,
        "profit_factor_after_funding_proxy": round(pf, 3) if isinstance(pf, (int, float)) else pf,
        "total_r_after_funding_proxy": round(sum(values), 2),
        "total_r_before_funding": round(sum(before), 2),
        "funding_proxy_total_r": round(sum(funding), 2),
        "avg_r_after_funding_proxy": round(sum(values) / len(values), 4) if values else None,
        "max_drawdown_r_trade_sequence": round(max_dd, 2),
        "signals_per_day": round(len(ordered) / period_days, 3) if period_days > 0 else None,
        "positive_coins": sum(value > 0 for value in per_coin.values()),
        "coins_with_trades": len(per_coin),
    }
    pf_value = report["profit_factor_after_funding_proxy"]
    report["robustness_gate"] = (
        len(ordered) >= min_trades
        and isinstance(pf_value, (int, float)) and pf_value >= 1.05
        and report["total_r_after_funding_proxy"] > 0
        and report["positive_coins"] >= 5
    )
    return report


def evaluate_snapshot(snapshot):
    periods = ("train_early", "train_late", "validation")
    results = {}
    symbols = []
    for config in VARIANTS:
        variant = {"config": config, "periods": {p: {"trades": [], "unresolved": 0, "days": None, "coins": {}} for p in periods}}
        for coin, candles in snapshot["candles"].items():
            if len(candles) < 3000:
                continue
            symbols.append(coin)
            count = len(candles)
            train_end, validation_end = int(count * 0.6), int(count * 0.8)
            train_mid = WARMUP + (train_end - WARMUP) // 2
            windows = {
                "train_early": (WARMUP, train_mid),
                "train_late": (train_mid, train_end),
                "validation": (train_end, validation_end),
            }
            events = snapshot.get("funding", {}).get(coin, [])
            event_times = [int(event["t"]) for event in events]
            mark_proxy = (
                [int(row["t"]) + M15_MS for row in candles],
                [float(row["c"]) for row in candles],
            )
            for period, (start, end) in windows.items():
                period_days = max(1 / 96, (candles[end - 1]["t"] - candles[start]["t"] + M15_MS) / 86_400_000)
                rows, unresolved = simulate_period(
                    coin, candles, events, event_times, mark_proxy, start, end, config
                )
                bucket = variant["periods"][period]
                bucket["trades"].extend(rows)
                bucket["unresolved"] += unresolved
                bucket["days"] = period_days if bucket["days"] is None else min(bucket["days"], period_days)
                bucket["coins"][coin] = rows
        variant_report = {}
        for period in periods:
            bucket = variant["periods"][period]
            report = summarize(bucket["trades"], bucket["days"] or 1.0, bucket["unresolved"])
            variant_report[period] = report
        variant_report["passes_all_periods"] = all(variant_report[p]["robustness_gate"] for p in periods)
        results[config["name"]] = variant_report

    return {
        "source": "Binance USD-M public archive; 3-year M15 klines and fundingRate archive",
        "symbols_tested": sorted(set(symbols)),
        "period_split": "Per symbol chronological 60/20/20; train split into early/late halves; final 20% holdout not scored",
        "production_reference": "strategy.py v1.0-scalp15m at frozen branch base; H1 trend + M15 pivot/Fibonacci retest + volume + 2-of-3 RSI/MACD/POC; ATR stop and 2R target",
        "costs": "0.12% round-trip fee+slippage model; stop-first OHLC; 16 M15 bar cooldown after close",
        "funding_method": "Approximate: use last fully closed trade-price M15 close before each funding calc_time; not exact exchange mark price. Results shown before and after this proxy.",
        "limitations": [
            "No exact exchange mark-price funding settlement; funding is a proxy.",
            "No spread/depth/partial-fill model beyond the fixed 0.12% round-trip cost.",
            "No shared-equity portfolio, cross-coin concurrency cap, or daily portfolio stop in this diagnostic.",
            "Unresolved positions at each period boundary are excluded and counted separately.",
            "Final 20% holdout was not scored.",
        ],
        "holdout_scored": False,
        "variants": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output", default="binance-live-m15-three-year-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    report = evaluate_snapshot(snapshot)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["variants"], ensure_ascii=False, indent=2))
    print(f"RESULTS_FILE={Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
