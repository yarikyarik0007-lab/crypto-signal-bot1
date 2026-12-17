"""Research-only 1h short pullback candidate. Never imported by the production bot."""
from __future__ import annotations

import math
from collections import defaultdict

M15_MS = 15 * 60 * 1000
H1_MS = 60 * 60 * 1000
WARMUP_BARS = 400
FEE_RATE = 0.0012

# Frozen candidate selected on train + validation only; holdout is intentionally not scored.
CANDIDATE = {
    "name": "h1_short_pullback_v1",
    "direction": "SHORT",
    "ema_fast": 20,
    "ema_trend": 50,
    "ema_regime": 200,
    "rsi_min": 35.0,
    "rsi_max": 55.0,
    "adx_min": 18.0,
    "stop_atr": 2.5,
    "take_r": 3.0,
    "entry_ttl_bars": 2,
    "cooldown_bars": 16,
    "fee_rate_round_trip": FEE_RATE,
}


def _finite(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def aggregate_closed_1h(candles):
    """Aggregate only complete, correctly aligned groups of four closed M15 candles."""
    by_hour = defaultdict(list)
    for candle in candles:
        try:
            t = int(candle["t"])
            values = [float(candle[k]) for k in ("o", "h", "l", "c", "v")]
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        o, high, low, close, volume = values
        if (t <= 0 or t % M15_MS or not all(math.isfinite(x) for x in values)
                or min(o, high, low, close) <= 0 or volume < 0
                or low > min(o, close) or high < max(o, close) or low > high):
            continue
        by_hour[(t // H1_MS) * H1_MS].append((t, o, high, low, close, volume))

    result = []
    for hour, rows in sorted(by_hour.items()):
        rows.sort(key=lambda x: x[0])
        expected = [hour + i * M15_MS for i in range(4)]
        if [row[0] for row in rows] != expected:
            continue
        result.append({
            "t": hour,
            "o": rows[0][1],
            "h": max(row[2] for row in rows),
            "l": min(row[3] for row in rows),
            "c": rows[-1][4],
            "v": sum(row[5] for row in rows),
        })
    return result


def _ewm(values, alpha, min_periods):
    out = [None] * len(values)
    previous = None
    count = 0
    for i, raw in enumerate(values):
        if raw is None or not _finite(raw):
            continue
        value = float(raw)
        previous = value if previous is None else previous + alpha * (value - previous)
        count += 1
        if count >= min_periods:
            out[i] = previous
    return out


def _ema(values, period):
    return _ewm(values, 2.0 / (period + 1.0), period)


def _rsi(closes, period=14):
    gains = [None]
    losses = [None]
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = _ewm(gains, 1.0 / period, period)
    avg_loss = _ewm(losses, 1.0 / period, period)
    result = [None] * len(closes)
    for i, (gain, loss) in enumerate(zip(avg_gain, avg_loss)):
        if gain is None or loss is None:
            continue
        if loss == 0:
            result[i] = 100.0 if gain > 0 else 50.0
        else:
            result[i] = 100.0 - 100.0 / (1.0 + gain / loss)
    return result


def _atr(candles, period=14):
    tr = [None]
    for i in range(1, len(candles)):
        previous_close = candles[i - 1]["c"]
        row = candles[i]
        tr.append(max(
            row["h"] - row["l"],
            abs(row["h"] - previous_close),
            abs(row["l"] - previous_close),
        ))
    return _ewm(tr, 1.0 / period, period)


def _adx(candles, period=14):
    plus_dm = [None]
    minus_dm = [None]
    for i in range(1, len(candles)):
        up = candles[i]["h"] - candles[i - 1]["h"]
        down = candles[i - 1]["l"] - candles[i]["l"]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    atr = _atr(candles, period)
    plus = _ewm(plus_dm, 1.0 / period, period)
    minus = _ewm(minus_dm, 1.0 / period, period)
    dx = [None] * len(candles)
    for i in range(len(candles)):
        if atr[i] is None or atr[i] <= 0 or plus[i] is None or minus[i] is None:
            continue
        pdi = 100.0 * plus[i] / atr[i]
        mdi = 100.0 * minus[i] / atr[i]
        denominator = pdi + mdi
        if denominator > 0:
            dx[i] = 100.0 * abs(pdi - mdi) / denominator
    return _ewm(dx, 1.0 / period, period)


def prepare_indicators(candles):
    """Return causal indicator arrays; index i reads candles only through i."""
    closes = [row["c"] for row in candles]
    return {
        "ema20": _ema(closes, 20),
        "ema50": _ema(closes, 50),
        "ema200": _ema(closes, 200),
        "rsi": _rsi(closes, 14),
        "atr": _atr(candles, 14),
        "adx": _adx(candles, 14),
    }


def evaluate_short_pullback(candles, indicators, index, *, config=CANDIDATE):
    """One closed-hour SHORT setup; returns None when any condition is absent."""
    if index < WARMUP_BARS or index >= len(candles):
        return None
    row = candles[index]
    names = ("ema20", "ema50", "ema200", "rsi", "atr", "adx")
    values = [indicators[name][index] for name in names]
    if any(value is None or not _finite(value) for value in values):
        return None
    ema20, ema50, ema200, rsi, atr, adx = map(float, values)
    if (ema50 >= ema200 or row["h"] < ema20 or row["c"] >= ema20
            or row["c"] >= row["o"]
            or not config["rsi_min"] <= rsi <= config["rsi_max"]
            or adx < config["adx_min"] or atr <= 0):
        return None
    risk = config["stop_atr"] * atr
    if risk <= 0 or not _finite(risk):
        return None
    entry = float(row["c"])
    return {
        "direction": "SHORT",
        "entry": entry,
        "stop": entry + risk,
        "take": entry - risk * config["take_r"],
        "atr": atr,
        "rsi": rsi,
        "adx": adx,
        "reason": "H1 EMA50<EMA200; откат к EMA20; медвежья свеча; RSI 35–55; ADX подтверждает тренд",
    }


def _find_short_entry(candles, start, entry, ttl):
    for index in range(start, min(start + ttl, len(candles))):
        row = candles[index]
        # If price opens below the planned entry, the market has moved away: do not chase.
        if row["o"] < entry:
            return None
        if row["l"] <= entry <= row["o"]:
            return index
    return None


def _resolve_short_exit(row, entry, stop, take, risk, *, entry_bar=False):
    """Conservative OHLC execution: adverse stop gaps, target without improvement, stop-first."""
    o, high, low = float(row["o"]), float(row["h"]), float(row["l"])
    if entry_bar:
        if o >= stop:
            return "LOSS", (entry - o) / risk, o
        if high >= stop:
            return "LOSS", -1.0, stop
        return None
    if o >= stop:
        return "LOSS", (entry - o) / risk, o
    if o <= take:
        return "WIN", (entry - take) / risk, take
    hit_stop = high >= stop
    hit_take = low <= take
    if hit_stop:
        return "LOSS", -1.0, stop
    if hit_take:
        return "WIN", (entry - take) / risk, take
    return None


def backtest_symbol(coin, candles, *, config=CANDIDATE):
    indicators = prepare_indicators(candles)
    trades = []
    index = WARMUP_BARS
    last_exit = -10**9
    while index < len(candles) - 2:
        if index - last_exit < config["cooldown_bars"]:
            index += 1
            continue
        signal = evaluate_short_pullback(candles, indicators, index, config=config)
        if signal is None:
            index += 1
            continue
        entry_index = _find_short_entry(
            candles, index + 1, signal["entry"], config["entry_ttl_bars"]
        )
        if entry_index is None:
            index += 1
            continue
        risk = signal["stop"] - signal["entry"]
        exit_result = None
        for exit_index in range(entry_index, len(candles)):
            result = _resolve_short_exit(
                candles[exit_index], signal["entry"], signal["stop"], signal["take"],
                risk, entry_bar=(exit_index == entry_index),
            )
            if result is not None:
                exit_result = (exit_index, result)
                break
        if exit_result is None:
            # Right-censored open trade: do not pretend it was a win or loss.
            break
        exit_index, (status, gross_r, exit_price) = exit_result
        net_r = gross_r - config["fee_rate_round_trip"] * signal["entry"] / risk
        trades.append({
            "coin": coin,
            "direction": "SHORT",
            "signal_time": candles[index]["t"],
            "entry_time": candles[entry_index]["t"],
            "exit_time": candles[exit_index]["t"],
            "entry": signal["entry"],
            "stop": signal["stop"],
            "take": signal["take"],
            "exit": exit_price,
            "status": status,
            "r": round(net_r, 4),
            "adx": round(signal["adx"], 2),
            "rsi": round(signal["rsi"], 2),
        })
        last_exit = exit_index
        index = exit_index + config["cooldown_bars"]
    return trades


def metrics(trades, period_days):
    ordered = sorted(trades, key=lambda row: (row["entry_time"], row["coin"]))
    rs = [float(row["r"]) for row in ordered]
    wins = sum(value for value in rs if value > 0)
    losses = -sum(value for value in rs if value < 0)
    equity = peak = max_drawdown = 0.0
    for value in rs:
        equity += value
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    return {
        "trades": len(rs),
        "win_rate_pct": round(sum(value > 0 for value in rs) / len(rs) * 100, 2) if rs else None,
        "profit_factor": round(wins / losses, 3) if losses else (None if not wins else "infinity"),
        "total_r_non_portfolio": round(sum(rs), 2),
        "avg_r": round(sum(rs) / len(rs), 4) if rs else None,
        "max_drawdown_r_trade_sequence": round(max_drawdown, 2),
        "signals_per_day": round(len(rs) / period_days, 2) if period_days > 0 else None,
    }


def chronological_split(candles):
    """60/20/20 index split. Holdout boundaries are returned but never scored here."""
    count = len(candles)
    return int(count * 0.6), int(count * 0.8)


def candidate_report(snapshot, *, config=CANDIDATE):
    all_trades = []
    per_coin = {}
    split_by_coin = {}
    train_days = validation_days = None
    for coin, rows in snapshot.items():
        hourly = aggregate_closed_1h(rows)
        if len(hourly) < WARMUP_BARS + 100:
            continue
        train_end, validation_end = chronological_split(hourly)
        trades = backtest_symbol(coin, hourly, config=config)
        all_trades.extend(trades)
        first = hourly[0]["t"]
        train_days_coin = (hourly[train_end - 1]["t"] + H1_MS - first) / 86_400_000
        validation_days_coin = (hourly[validation_end - 1]["t"] - hourly[train_end]["t"] + H1_MS) / 86_400_000
        train_days = train_days_coin if train_days is None else min(train_days, train_days_coin)
        validation_days = validation_days_coin if validation_days is None else min(validation_days, validation_days_coin)
        train_trades = [row for row in trades if row["entry_time"] < hourly[train_end]["t"]]
        validation_trades = [
            row for row in trades
            if hourly[train_end]["t"] <= row["entry_time"] < hourly[validation_end]["t"]
        ]
        split_by_coin[coin] = {
            "train": metrics(train_trades, train_days_coin),
            "validation": metrics(validation_trades, validation_days_coin),
        }
        per_coin[coin] = {
            "closed_1h_candles": len(hourly),
            "first_hour_utc_ms": first,
            "last_hour_utc_ms": hourly[-1]["t"],
        }

    if len(per_coin) < 8:
        raise RuntimeError(f"Only {len(per_coin)} symbols have sufficient complete 1h candles; need at least 8.")
    first_hour = min(row["first_hour_utc_ms"] for row in per_coin.values())
    # All selected symbols share the same 15m snapshot horizon; periods are approximated from BTC-equivalent windows.
    train_end_time = min(
        rows[int(len(aggregate_closed_1h(snapshot[coin])) * 0.6)]["t"]
        for coin, rows in ((coin, aggregate_closed_1h(snapshot[coin])) for coin in per_coin)
    )
    validation_end_time = min(
        rows[int(len(rows) * 0.8)]["t"]
        for coin in per_coin
        for rows in [aggregate_closed_1h(snapshot[coin])]
    )
    train_trades = [row for row in all_trades if row["entry_time"] < train_end_time]
    validation_trades = [
        row for row in all_trades
        if train_end_time <= row["entry_time"] < validation_end_time
    ]
    report = {
        "candidate": dict(config),
        "symbols_tested": sorted(per_coin),
        "train": metrics(train_trades, train_days or 1.0),
        "validation": metrics(validation_trades, validation_days or 1.0),
        "per_coin": split_by_coin,
        "holdout": {
            "status": "NOT SCORED",
            "reason": "Reserved for future independent validation; do not tune against this period.",
        },
        "methodology": {
            "source_timeframe": "BingX closed 15m candles aggregated into complete UTC 1h candles",
            "signal_timeframe": "1h",
            "entry": "next two 1h candles; trigger at signal close; cancel if opening gap moves below planned SHORT entry",
            "stop": "2.5 x 1h ATR(14)",
            "take_profit": "3R",
            "execution": "adverse stop gap at open; target gap at target; stop-first on same-candle ambiguity; entry-candle target-only touch ignored",
            "round_trip_cost_rate": config["fee_rate_round_trip"],
            "cooldown": "16 closed 1h candles after exit per coin",
            "portfolio_note": "R sums and drawdown are trade-sequence diagnostics, not portfolio returns; simultaneous correlated positions and shared capital are not modeled.",
            "selection_note": "Candidate parameters are frozen; train/validation are descriptive; holdout is not scored.",
        },
    }
    return report
