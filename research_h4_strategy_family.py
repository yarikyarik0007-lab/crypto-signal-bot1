"""Predeclared H4 strategy-family research on the immutable 3-year Binance snapshot.

No parameter sweep. Three distinct hypotheses are tested with fixed rules:
1) trend pullback, 2) sideways Bollinger/RSI mean reversion, 3) ADX Donchian breakout.
Per-symbol chronological 60/20/20; train split into early/late; final 20% untouched.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import json
import math
from pathlib import Path
import statistics

M15_MS = 900_000
H4_MS = 14_400_000
FEE_RATE = 0.0012
COOLDOWN_H4 = 4
WARMUP = 220
MIN_TRADES = 25

STRATEGIES = ("trend_pullback", "range_mean_reversion", "adx_donchian_breakout")


def aggregate_h4(candles):
    groups = {}
    for c in candles:
        groups.setdefault(int(c["t"]) // H4_MS, []).append(c)
    result = []
    for key, rows in sorted(groups.items()):
        if len(rows) != 16:
            continue
        rows.sort(key=lambda x: x["t"])
        expected = [key * H4_MS + i * M15_MS for i in range(16)]
        if [int(x["t"]) for x in rows] != expected:
            continue
        result.append({
            "t": key * H4_MS,
            "o": rows[0]["o"],
            "h": max(x["h"] for x in rows),
            "l": min(x["l"] for x in rows),
            "c": rows[-1]["c"],
            "v": sum(x["v"] for x in rows),
        })
    return result


def ema(values, period):
    if len(values) < period:
        return None
    value = sum(values[:period]) / period
    alpha = 2 / (period + 1)
    for x in values[period:]:
        value += alpha * (x - value)
    return value


def rsi(values, period=14):
    if len(values) < period + 1:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    return 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)


def atr(rows, period=14):
    if len(rows) < period + 1:
        return None
    tr = []
    for i in range(1, len(rows)):
        c, p = rows[i], rows[i - 1]
        tr.append(max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"])))
    value = sum(tr[:period]) / period
    for x in tr[period:]:
        value = (value * (period - 1) + x) / period
    return value


def adx(rows, period=14):
    if len(rows) < period * 2 + 1:
        return None
    trs, plus, minus = [], [], []
    for i in range(1, len(rows)):
        c, p = rows[i], rows[i - 1]
        up, down = c["h"] - p["h"], p["l"] - c["l"]
        trs.append(max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"])))
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)

    def smooth(values):
        out = []
        current = sum(values[:period])
        out.append(current)
        for value in values[period:]:
            current = current - current / period + value
            out.append(current)
        return out

    tr_s, p_s, m_s = smooth(trs), smooth(plus), smooth(minus)
    dx = []
    for t, p, m in zip(tr_s, p_s, m_s):
        if t <= 0:
            continue
        pdi, mdi = 100 * p / t, 100 * m / t
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0)
    if len(dx) < period:
        return None
    value = sum(dx[:period]) / period
    for x in dx[period:]:
        value = (value * (period - 1) + x) / period
    return value


def bollinger(values, period=20, width=2.0):
    if len(values) < period:
        return None
    window = values[-period:]
    mean = sum(window) / period
    sd = statistics.pstdev(window)
    return mean, mean + width * sd, mean - width * sd


def evaluate(rows, i, strategy):
    """Use data through the just-closed signal bar i only."""
    if i < WARMUP:
        return None
    window = rows[:i + 1]
    cur, prev = window[-1], window[-2]
    closes = [x["c"] for x in window]
    volumes = [x["v"] for x in window]
    a = atr(window[-100:])
    if not a or a <= 0:
        return None
    r = rsi(closes[-100:])
    strength = adx(window[-100:])
    if r is None or strength is None:
        return None

    direction = None
    distance = None
    target_r = 2.0

    if strategy == "trend_pullback":
        fast, mid, slow = ema(closes[-100:], 20), ema(closes[-150:], 50), ema(closes[-220:], 200)
        avg_vol = sum(volumes[-21:-1]) / 20
        if not avg_vol or cur["v"] < avg_vol * 1.2 or strength < 18:
            return None
        if fast is None or mid is None or slow is None:
            return None
        if mid > slow and cur["c"] > mid and cur["l"] <= fast and cur["c"] > fast and 45 <= r <= 65:
            direction = 1
        elif mid < slow and cur["c"] < mid and cur["h"] >= fast and cur["c"] < fast and 35 <= r <= 55:
            direction = -1
        distance, target_r = 2.0 * a, 3.0

    elif strategy == "range_mean_reversion":
        bands_prev = bollinger(closes[:-1], 20, 2.0)
        bands = bollinger(closes, 20, 2.0)
        if bands_prev is None or bands is None or strength >= 18:
            return None
        _, upper_prev, lower_prev = bands_prev
        middle, upper, lower = bands
        if prev["c"] < lower_prev and cur["c"] > lower and r <= 35:
            direction = 1
            target_r = (middle - cur["c"]) / (1.5 * a)
        elif prev["c"] > upper_prev and cur["c"] < upper and r >= 65:
            direction = -1
            target_r = (cur["c"] - middle) / (1.5 * a)
        distance = 1.5 * a
        if target_r < 1.5:
            return None
        target_r = min(target_r, 3.0)

    elif strategy == "adx_donchian_breakout":
        prior = window[-21:-1]
        avg_vol = sum(volumes[-21:-1]) / 20
        if not avg_vol or cur["v"] < avg_vol * 1.2 or strength < 22:
            return None
        upper, lower = max(x["h"] for x in prior), min(x["l"] for x in prior)
        if cur["c"] > upper:
            direction = 1
        elif cur["c"] < lower:
            direction = -1
        distance, target_r = 2.0 * a, 3.0
    else:
        raise ValueError(f"unknown strategy {strategy}")

    if direction is None or distance is None or not math.isfinite(distance):
        return None
    if not 0.003 <= distance / cur["c"] <= 0.04:
        return None
    return {"direction": direction, "distance": distance, "target_r": target_r, "signal_close": cur["c"], "atr": a}


def funding_r(entry_time, exit_time, direction, entry, stop, events, event_times, close_times, closes):
    risk = abs(entry - stop)
    if risk <= 0:
        return 0.0
    sign = 1 if direction == 1 else -1
    total = 0.0
    lo, hi = bisect.bisect_left(event_times, entry_time), bisect.bisect_right(event_times, exit_time)
    for ev in events[lo:hi]:
        idx = bisect.bisect_right(close_times, int(ev["t"])) - 1
        if idx >= 0:
            total += (-sign * float(ev["rate"]) * closes[idx]) / risk
    return total


def simulate(rows, coin, events, strategy, start, end):
    trades, unresolved, skipped_gap = [], 0, 0
    event_times = [int(x["t"]) for x in events]
    close_times = [int(x["t"]) + H4_MS for x in rows]
    close_prices = [float(x["c"]) for x in rows]
    i = max(start, WARMUP)
    while i < end - 2:
        sig = evaluate(rows, i, strategy)
        if sig is None:
            i += 1
            continue
        entry_bar = rows[i + 1]
        direction = sig["direction"]
        # Avoid chasing a large overnight/next-bar gap.
        if (entry_bar["o"] - sig["signal_close"]) * direction > 0.25 * sig["atr"]:
            skipped_gap += 1
            i += 1
            continue
        entry = float(entry_bar["o"])
        distance = float(sig["distance"])
        stop = entry - direction * distance
        target = entry + direction * distance * float(sig["target_r"])
        exit_idx, gross, exit_price = None, None, None
        for j in range(i + 1, end):
            bar = rows[j]
            hit_stop = bar["l"] <= stop if direction == 1 else bar["h"] >= stop
            hit_target = bar["h"] >= target if direction == 1 else bar["l"] <= target
            if hit_stop or hit_target:
                if hit_stop:
                    gross, exit_price = -1.0, stop
                else:
                    gross, exit_price = float(sig["target_r"]), target
                exit_idx = j
                break
        if exit_idx is None:
            unresolved += 1
            break
        fee = FEE_RATE * entry / distance
        net = gross - fee
        entry_time = int(entry_bar["t"]) + H4_MS
        exit_time = int(rows[exit_idx]["t"]) + H4_MS
        f = funding_r(entry_time, exit_time, direction, entry, stop, events, event_times, close_times, close_prices)
        trades.append({
            "coin": coin, "direction": "LONG" if direction == 1 else "SHORT",
            "entry_time": entry_time, "exit_time": exit_time,
            "entry": entry, "stop": stop, "target": target,
            "gross_r": gross, "fee_r": fee, "funding_proxy_r": f, "r": net + f,
        })
        i = exit_idx + COOLDOWN_H4
    return trades, unresolved, skipped_gap


def summarize(trades, days, unresolved, skipped_gap):
    rows = sorted(trades, key=lambda x: (x["entry_time"], x["coin"]))
    values = [x["r"] for x in rows]
    wins = sum(x for x in values if x > 0)
    losses = -sum(x for x in values if x < 0)
    pf = wins / losses if losses else (None if not wins else "infinity")
    equity = peak = dd = 0.0
    for x in values:
        equity += x
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    by_coin = {}
    by_dir = {}
    for x in rows:
        by_coin[x["coin"]] = by_coin.get(x["coin"], 0.0) + x["r"]
        by_dir.setdefault(x["direction"], []).append(x["r"])
    report = {
        "trades": len(rows),
        "wins": sum(x > 0 for x in values),
        "losses": sum(x < 0 for x in values),
        "win_rate_pct": round(sum(x > 0 for x in values) / len(values) * 100, 2) if values else None,
        "profit_factor": round(pf, 3) if isinstance(pf, (int, float)) else pf,
        "total_r": round(sum(values), 2),
        "avg_r": round(sum(values) / len(values), 4) if values else None,
        "max_drawdown_trade_sequence_r": round(dd, 2),
        "signals_per_day": round(len(rows) / days, 3) if days else None,
        "positive_coins": sum(x > 0 for x in by_coin.values()),
        "coins_with_trades": len(by_coin),
        "long_trades": len(by_dir.get("LONG", [])),
        "long_net_r": round(sum(by_dir.get("LONG", [])), 2),
        "short_trades": len(by_dir.get("SHORT", [])),
        "short_net_r": round(sum(by_dir.get("SHORT", [])), 2),
        "unresolved": unresolved,
        "skipped_gap": skipped_gap,
        "robustness_gate": (
            len(rows) >= MIN_TRADES and isinstance(pf, (int, float)) and pf >= 1.05
            and sum(values) > 0 and sum(x > 0 for x in by_coin.values()) >= 5
        ),
    }
    return report


def run_snapshot(snapshot):
    results = {}
    for strategy in STRATEGIES:
        periods = {name: {"trades": [], "unresolved": 0, "skipped_gap": 0, "days": None} for name in ("train_early", "train_late", "validation")}
        coin_reports = {}
        for coin, m15 in snapshot["candles"].items():
            h4 = aggregate_h4(m15)
            if len(h4) < 1200:
                continue
            n = len(h4)
            train_end, validation_end = int(n * 0.6), int(n * 0.8)
            train_mid = WARMUP + (train_end - WARMUP) // 2
            cuts = {
                "train_early": (WARMUP, train_mid),
                "train_late": (train_mid, train_end),
                "validation": (train_end, validation_end),
            }
            events = snapshot.get("funding", {}).get(coin, [])
            coin_reports[coin] = {}
            for name, (start, end) in cuts.items():
                days = max(1 / 6, (h4[end - 1]["t"] - h4[start]["t"] + H4_MS) / 86_400_000)
                trades, unresolved, skipped = simulate(h4, coin, events, strategy, start, end)
                periods[name]["trades"].extend(trades)
                periods[name]["unresolved"] += unresolved
                periods[name]["skipped_gap"] += skipped
                periods[name]["days"] = days if periods[name]["days"] is None else min(periods[name]["days"], days)
                coin_reports[coin][name] = summarize(trades, days, unresolved, skipped)
        for name, bucket in periods.items():
            bucket["summary"] = summarize(bucket["trades"], bucket["days"] or 1.0, bucket["unresolved"], bucket["skipped_gap"])
            del bucket["trades"]
        results[strategy] = {
            "periods": {name: bucket["summary"] for name, bucket in periods.items()},
            "coins": coin_reports,
            "passes_all_periods": all(periods[p]["summary"]["robustness_gate"] for p in periods),
        }
    return {
        "source": "Binance USD-M official public archive; 3-year M15 klines aggregated to complete H4 bars",
        "symbols": sorted(snapshot["candles"]),
        "split": "Per-symbol chronological 60/20/20; train split into early/late; final 20% not scored",
        "rules": {
            "trend_pullback": "H4 EMA50/EMA200 trend; retest EMA20; RSI 45-65 LONG / 35-55 SHORT; ADX>=18; volume>=1.2x; stop 2 ATR; target 3R.",
            "range_mean_reversion": "ADX<18; Bollinger(20,2) close re-entry after outside close; RSI<=35 LONG / >=65 SHORT; stop 1.5 ATR; target middle band; minimum RR 1.5, cap 3R.",
            "adx_donchian_breakout": "20-bar Donchian breakout; ADX>=22; volume>=1.2x; stop 2 ATR; target 3R.",
        },
        "execution": "Entry next H4 open; skip gap beyond 0.25 ATR; stop-first OHLC; 0.12% round-trip costs; 4 H4-bar cooldown; approximate funding proxy.",
        "limitations": [
            "Funding uses last fully closed trade-price M15 close as a mark-price proxy, not exact exchange mark-price settlement.",
            "No shared-equity portfolio, correlation cap, partial fills, depth, or intrabar mark-to-market drawdown.",
            "Final 20% holdout not scored.",
        ],
        "holdout_scored": False,
        "strategies": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", default="binance-three-year-funding-snapshot.json.gz")
    parser.add_argument("--output", default="binance-h4-strategy-family-results.json")
    args = parser.parse_args()
    with gzip.open(args.snapshot, "rt", encoding="utf-8") as f:
        snapshot = json.load(f)
    result = run_snapshot(snapshot)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v["periods"] for k, v in result["strategies"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
