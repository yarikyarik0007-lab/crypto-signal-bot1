"""Research-only zone trading engine (v1.2).

No live execution hooks. Inputs are chronological OHLCV candles (oldest first).
All signal features use completed candles only; pivots are confirmed with right bars.
"""
from __future__ import annotations

from math import isfinite
from statistics import median

FIB_RATIOS = (0.5, 0.618, 0.786)


def _valid(c):
    try:
        return all(isfinite(float(c[k])) for k in ("o", "h", "l", "c", "v")) and float(c["h"]) >= float(c["l"]) and float(c["v"]) >= 0
    except (KeyError, TypeError, ValueError):
        return False


def _ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    out = sum(values[:period]) / period
    for value in values[period:]:
        out += alpha * (value - out)
    return out


def _atr(candles, period=14):
    tail = candles[-(period + 1):]
    if len(tail) < 2:
        return None
    tr = []
    for i in range(1, len(tail)):
        p = float(tail[i - 1]["c"])
        c = tail[i]
        tr.append(max(float(c["h"]) - float(c["l"]), abs(float(c["h"]) - p), abs(float(c["l"]) - p)))
    return sum(tr) / len(tr) if tr else None



def _heikin_ashi_last(candles):
    """Return the last two completed Heikin-Ashi candles."""
    if len(candles) < 2:
        return []
    ha_open = (float(candles[0]["o"]) + float(candles[0]["c"])) / 2
    ha_close = (float(candles[0]["o"]) + float(candles[0]["h"]) +
                float(candles[0]["l"]) + float(candles[0]["c"])) / 4
    values = [(ha_open, ha_close)]
    for candle in candles[1:]:
        close = (float(candle["o"]) + float(candle["h"]) +
                 float(candle["l"]) + float(candle["c"])) / 4
        open_ = (ha_open + ha_close) / 2
        values.append((open_, close))
        ha_open, ha_close = open_, close
    return values[-2:]


def _rsi(candles, period=14):
    if len(candles) < period + 1:
        return None
    changes = [float(candles[i]["c"]) - float(candles[i-1]["c"])
               for i in range(len(candles)-period, len(candles))]
    gains = sum(max(x, 0.0) for x in changes) / period
    losses = sum(max(-x, 0.0) for x in changes) / period
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    rs = gains / losses
    return 100.0 - 100.0 / (1.0 + rs)


def _mfi(candles, period=14):
    if len(candles) < period + 1:
        return None
    positive = negative = 0.0
    start = len(candles) - period
    for i in range(start, len(candles)):
        cur, prev = candles[i], candles[i-1]
        typical = (float(cur["h"]) + float(cur["l"]) + float(cur["c"])) / 3
        prev_typical = (float(prev["h"]) + float(prev["l"]) + float(prev["c"])) / 3
        flow = typical * float(cur["v"])
        if typical > prev_typical:
            positive += flow
        elif typical < prev_typical:
            negative += flow
    if negative == 0:
        return 100.0 if positive > 0 else 50.0
    ratio = positive / negative
    return 100.0 - 100.0 / (1.0 + ratio)


def _bollinger(candles, period=20, deviations=2.0):
    if len(candles) < period:
        return None
    values = [float(x["c"]) for x in candles[-period:]]
    mean = sum(values) / period
    variance = sum((x - mean) ** 2 for x in values) / period
    std = variance ** 0.5
    return mean - deviations * std, mean + deviations * std


def _confirmed_pivots(candles, side, left=2, right=2):
    """Return pivots whose right-hand confirmation bars have already closed."""
    pivots = []
    for i in range(left, len(candles) - right):
        window = candles[i-left:i+right+1]
        value = float(candles[i]["l" if side == "support" else "h"])
        values = [float(x["l" if side == "support" else "h"]) for x in window]
        if side == "support":
            valid = value <= min(values[:left]) and value < min(values[left+1:])
        else:
            valid = value >= max(values[:left]) and value > max(values[left+1:])
        if valid:
            pivots.append((value, i, float(candles[i]["v"])))
    return pivots


def _zones(candles, side, lookback=240):
    data = candles[-lookback:]
    if len(data) < 12:
        return []
    atr = _atr(data) or 0.0
    price = float(data[-1]["c"])
    tolerance = max(price * 0.0025, atr * 0.45)
    half_width = max(price * 0.0012, atr * 0.18)
    pivots = sorted(_confirmed_pivots(data, side), key=lambda x: x[0])
    groups = []
    for p in pivots:
        if groups and abs(p[0] - median(x[0] for x in groups[-1])) <= tolerance:
            groups[-1].append(p)
        else:
            groups.append([p])
    out = []
    last = len(data) - 1
    for group in groups:
        center = median(x[0] for x in group)
        touches = len(group)
        age = last - max(x[1] for x in group)
        strength = min(100, 25 + min(touches, 5) * 12 + max(0, 10 - int(age / max(1, len(data)) * 10)))
        out.append({
            "side": side, "center": center, "lower": center - half_width,
            "upper": center + half_width, "touches": touches,
            "strength": int(strength), "last_touch": max(x[1] for x in group),
            "pivot_volume": sum(x[2] for x in group),
        })
    return sorted(out, key=lambda z: (-z["strength"], abs(z["center"] - price)))


def _fib_levels(candles):
    """Retracement levels from latest confirmed swing low/high, no future bars."""
    lows = _confirmed_pivots(candles, "support")
    highs = _confirmed_pivots(candles, "resistance")
    if not lows or not highs:
        return []
    low = max(lows, key=lambda x: x[1])
    high = max(highs, key=lambda x: x[1])
    if low[1] < high[1]:
        lo, hi = low[0], high[0]
        return [{"ratio": r, "price": hi - (hi - lo) * r} for r in FIB_RATIOS]
    lo, hi = low[0], high[0]
    return [{"ratio": r, "price": lo + (hi - lo) * r} for r in FIB_RATIOS]


def analyze_setup(m15, h1, h4, m1=None, *, min_zone_strength=55,
                  min_volume_ratio=1.25, min_rr=1.5, variant="baseline"):
    """Return a candidate setup or None. m1 is optional and never assumed present.

    A setup requires a confirmed H4 trend, a retest/reclaim of a repeated M15
    zone, relative volume and Fib confluence. M1 can confirm entry timing but
    is not mandatory for research backtests.
    """
    # Feature calculations are bounded to recent history. Avoid rescanning the
    # full multi-month prefix on every M15 candidate during historical testing.
    if not all(isinstance(x, (list, tuple)) and len(x) >= 60 for x in (m15, h1, h4)):
        return None
    if not all(_valid(c) for c in m15[-240:]) or not all(_valid(c) for c in h1[-200:]) or not all(_valid(c) for c in h4[-200:]):
        return None
    s = m15[-1]
    price = float(s["c"])
    trend_h1 = h1[-200:]
    trend_h4 = h4[-200:]
    closes1 = [float(c["c"]) for c in trend_h1]
    closes4 = [float(c["c"]) for c in trend_h4]
    fast1, slow1 = _ema(closes1, 20), _ema(closes1, 50)
    fast4, slow4 = _ema(closes4, 20), _ema(closes4, 50)
    if None in (fast1, slow1, fast4, slow4):
        return None
    h1_up = fast1 > slow1 and closes1[-1] > slow1
    h1_down = fast1 < slow1 and closes1[-1] < slow1
    h4_up = fast4 > slow4 and closes4[-1] > slow4
    h4_down = fast4 < slow4 and closes4[-1] < slow4
    if h1_up and h4_up:
        direction, side = "LONG", "support"
    elif h1_down and h4_down:
        direction, side = "SHORT", "resistance"
    else:
        return None

    # Cheap high-selectivity gate first: avoid rebuilding pivot clusters and
    # Fib levels for candles that cannot pass relative-volume confirmation.
    prior_volumes = [float(c["v"]) for c in m15[-21:-1]]
    avg_volume = sum(prior_volumes) / len(prior_volumes) if prior_volumes else 0
    volume_ratio = float(s["v"]) / avg_volume if avg_volume > 0 else 0
    if volume_ratio < min_volume_ratio:
        return None

    zones = _zones(m15, side)
    candidates = [z for z in zones if z["strength"] >= min_zone_strength and z["lower"] <= float(s["h"]) and z["upper"] >= float(s["l"])]
    if not candidates:
        return None
    zone = min(candidates, key=lambda z: abs(price - z["center"]))
    # Require reclaim/ rejection close, not just a touch.
    if direction == "LONG" and not (float(s["l"]) <= zone["upper"] and price > zone["center"] and price > float(s["o"])):
        return None
    if direction == "SHORT" and not (float(s["h"]) >= zone["lower"] and price < zone["center"] and price < float(s["o"])):
        return None


    # Independent research variants inspired by public Freqtrade examples.
    # These are original OHLCV implementations, not copied strategy code.
    if variant == "ha_trend":
        ha = _heikin_ashi_last(m15[-60:])
        ema20 = _ema([float(x["c"]) for x in m15[-200:]], 20)
        if len(ha) != 2 or ema20 is None:
            return None
        prev_open, prev_close = ha[-2]
        last_open, last_close = ha[-1]
        if direction == "LONG":
            if not (last_close > last_open and last_close > prev_close and price > ema20):
                return None
        else:
            if not (last_close < last_open and last_close < prev_close and price < ema20):
                return None
    elif variant == "bb_rsi_mfi":
        bands = _bollinger(m15, 20, 2.0)
        rsi, mfi = _rsi(m15, 14), _mfi(m15, 14)
        if bands is None or rsi is None or mfi is None:
            return None
        lower, upper = bands
        if direction == "LONG":
            if not (float(s["l"]) <= lower and price > lower and rsi <= 50 and mfi <= 55):
                return None
        else:
            if not (float(s["h"]) >= upper and price < upper and rsi >= 50 and mfi >= 45):
                return None
    elif variant != "baseline":
        raise ValueError(f"Unknown strategy variant: {variant}")

    fib = _fib_levels(m15[-240:])
    atr = _atr(m15[-100:])
    if not fib or not atr or price <= 0:
        return None
    fib_match = min(fib, key=lambda f: abs(f["price"] - zone["center"]) / price)
    fib_distance = abs(fib_match["price"] - zone["center"]) / price
    if fib_distance > 0.006:
        return None

    # Conservative structural stop outside the zone plus volatility buffer.
    buffer = max(0.25 * atr, price * 0.0005)
    stop = zone["lower"] - buffer if direction == "LONG" else zone["upper"] + buffer
    risk = abs(price - stop)
    if risk <= 0:
        return None
    # Target is at least 1.5R; a later opposite zone can be used by caller to cap target.
    take = price + risk * 2 if direction == "LONG" else price - risk * 2
    rr = abs(take - price) / risk
    if rr < min_rr:
        return None

    entry_mode = "M15_ZONE_RECLAIM"
    if m1 and len(m1) >= 3 and all(_valid(c) for c in m1[-3:]):
        micro = m1[-1]
        confirmed = (float(micro["c"]) > float(micro["o"]) if direction == "LONG"
                     else float(micro["c"]) < float(micro["o"]))
        if not confirmed:
            return None
        entry_mode = "M1_CONFIRMATION"
    return {
        "direction": direction, "entry_price": price, "sl_price": stop,
        "tp_price": take, "rr": rr, "entry_mode": entry_mode,
        "zone": zone, "fib": fib_match, "fib_distance_pct": fib_distance * 100,
        "volume_ratio": volume_ratio, "atr": atr,
        "trend_h1": "UP" if direction == "LONG" else "DOWN",
        "trend_h4": "UP" if direction == "LONG" else "DOWN",
    }


def resolve_on_minutes(setup, minute_candles, *, fee_rate=0.0012, max_minutes=240):
    """Resolve after entry using chronological M1 candles; SL wins if both hit."""
    if not setup or not minute_candles:
        return None
    direction = setup["direction"]
    entry, stop, take = (float(setup[k]) for k in ("entry_price", "sl_price", "tp_price"))
    risk = abs(entry - stop)
    for candle in minute_candles[:max_minutes]:
        if not _valid(candle):
            continue
        if direction == "LONG":
            hit_sl, hit_tp = float(candle["l"]) <= stop, float(candle["h"]) >= take
        else:
            hit_sl, hit_tp = float(candle["h"]) >= stop, float(candle["l"]) <= take
        if hit_sl or hit_tp:
            win = hit_tp and not hit_sl
            gross_r = abs(take - entry) / risk if win else -1.0
            net_r = gross_r - fee_rate * entry / risk
            return {"result": "WIN" if win else "LOSS", "r": round(net_r, 4),
                    "exit_price": take if win else stop, "bars_held": minute_candles.index(candle) + 1,
                    "exit_reason": "TAKE_PROFIT" if win else "STOP_LOSS"}
    return {"result": "OPEN", "r": None, "exit_price": None,
            "bars_held": min(len(minute_candles), max_minutes), "exit_reason": "TIMEOUT"}
