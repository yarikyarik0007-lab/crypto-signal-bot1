"""Research-only H1 LONG pullback candidate; never imported by production."""
from __future__ import annotations

import math
from research_strategy_1h import (
    WARMUP_BARS, H1_MS, aggregate_closed_1h, prepare_indicators,
    chronological_split, metrics,
)

CANDIDATE = {
    "name": "h1_long_pullback_v1",
    "direction": "LONG",
    "ema_fast": 20,
    "ema_trend": 50,
    "ema_regime": 200,
    "rsi_min": 45.0,
    "rsi_max": 65.0,
    "adx_min": 18.0,
    "stop_atr": 2.5,
    "take_r": 3.0,
    "entry_ttl_bars": 2,
    "cooldown_bars": 16,
    "fee_rate_round_trip": 0.0012,
}


def _finite(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def evaluate_long_pullback(candles, indicators, index, *, config=CANDIDATE):
    if index < WARMUP_BARS or index >= len(candles):
        return None
    row = candles[index]
    names = ("ema20", "ema50", "ema200", "rsi", "atr", "adx")
    values = [indicators[name][index] for name in names]
    if any(value is None or not _finite(value) for value in values):
        return None
    ema20, ema50, ema200, rsi, atr, adx = map(float, values)
    if (ema50 <= ema200 or row["l"] > ema20 or row["c"] <= ema20
            or row["c"] <= row["o"]
            or not config["rsi_min"] <= rsi <= config["rsi_max"]
            or adx < config["adx_min"] or atr <= 0):
        return None
    risk = config["stop_atr"] * atr
    if risk <= 0 or not _finite(risk):
        return None
    entry = float(row["c"])
    return {
        "direction": "LONG", "entry": entry, "stop": entry - risk,
        "take": entry + risk * config["take_r"], "atr": atr,
        "rsi": rsi, "adx": adx,
        "reason": "H1 EMA50>EMA200; откат к EMA20; бычья свеча; RSI 45–65; ADX подтверждает тренд",
    }


def _find_long_entry(candles, start, entry, ttl, end_index):
    for index in range(start, min(start + ttl, end_index, len(candles))):
        row = candles[index]
        # If price opens above planned entry, do not chase.
        if row["o"] > entry:
            return None
        if row["o"] <= entry <= row["h"]:
            return index
    return None


def _resolve_long_exit(row, stop, take, risk, *, entry_bar=False):
    o, high, low = float(row["o"]), float(row["h"]), float(row["l"])
    if entry_bar:
        if o <= stop:
            return "LOSS", (o - (stop + risk)) / risk, o
        if low <= stop:
            return "LOSS", -1.0, stop
        return None
    if o <= stop:
        return "LOSS", (o - (stop + risk)) / risk, o
    if o >= take:
        return "WIN", 3.0, take
    if low <= stop:
        return "LOSS", -1.0, stop
    if high >= take:
        return "WIN", 3.0, take
    return None


def backtest_symbol(coin, candles, *, config=CANDIDATE, start_index=WARMUP_BARS, end_index=None):
    indicators = prepare_indicators(candles)
    trades = []
    end_index = min(len(candles), end_index if end_index is not None else len(candles))
    index = max(WARMUP_BARS, start_index)
    last_exit = index - config["cooldown_bars"] - 1
    while index < end_index - 2:
        if index - last_exit < config["cooldown_bars"]:
            index += 1
            continue
        signal = evaluate_long_pullback(candles, indicators, index, config=config)
        if signal is None:
            index += 1
            continue
        entry_index = _find_long_entry(
            candles, index + 1, signal["entry"], config["entry_ttl_bars"], end_index
        )
        if entry_index is None:
            index += 1
            continue
        risk = signal["entry"] - signal["stop"]
        result = None
        for exit_index in range(entry_index, end_index):
            outcome = _resolve_long_exit(
                candles[exit_index], signal["stop"], signal["take"], risk,
                entry_bar=(exit_index == entry_index),
            )
            if outcome is not None:
                result = (exit_index, outcome)
                break
        if result is None:
            break
        exit_index, (status, gross_r, exit_price) = result
        net_r = gross_r - config["fee_rate_round_trip"] * signal["entry"] / risk
        trades.append({
            "coin": coin, "direction": "LONG",
            "signal_time": candles[index]["t"], "entry_time": candles[entry_index]["t"],
            "exit_time": candles[exit_index]["t"], "entry": signal["entry"],
            "stop": signal["stop"], "take": signal["take"], "exit": exit_price,
            "status": status, "r": round(net_r, 4),
            "adx": round(signal["adx"], 2), "rsi": round(signal["rsi"], 2),
        })
        last_exit = exit_index
        index = exit_index + config["cooldown_bars"]
    return trades


def candidate_report(snapshot, *, config=CANDIDATE, source_label="BingX USD-M"):
    per_coin, train_trades, validation_trades = {}, [], []
    train_days = validation_days = None
    for coin, rows in snapshot.items():
        hourly = aggregate_closed_1h(rows)
        if len(hourly) < WARMUP_BARS + 100:
            continue
        train_end, validation_end = chronological_split(hourly)
        train_rows = backtest_symbol(
            coin, hourly, config=config, start_index=WARMUP_BARS, end_index=train_end
        )
        validation_rows = backtest_symbol(
            coin, hourly, config=config, start_index=train_end, end_index=validation_end
        )
        train_trades.extend(train_rows)
        validation_trades.extend(validation_rows)
        train_span = (hourly[train_end - 1]["t"] - hourly[WARMUP_BARS]["t"] + H1_MS) / 86_400_000
        validation_span = (hourly[validation_end - 1]["t"] - hourly[train_end]["t"] + H1_MS) / 86_400_000
        train_days = train_span if train_days is None else min(train_days, train_span)
        validation_days = validation_span if validation_days is None else min(validation_days, validation_span)
        per_coin[coin] = {
            "train": metrics(train_rows, train_span),
            "validation": metrics(validation_rows, validation_span),
        }
    if len(per_coin) < 8:
        raise RuntimeError(f"Only {len(per_coin)} symbols have sufficient complete 1h candles; need at least 8.")
    return {
        "candidate": dict(config),
        "symbols_tested": sorted(per_coin),
        "train": metrics(train_trades, train_days or 1.0),
        "validation": metrics(validation_trades, validation_days or 1.0),
        "per_coin": per_coin,
        "holdout": {"status": "NOT SCORED", "reason": "Reserved for independent future validation; do not tune against this period."},
        "methodology": {
            "source_timeframe": f"{source_label} closed M15 aggregated into complete UTC H1 candles",
            "signal_timeframe": "H1",
            "entry": "next two H1 candles; cancel if opening gap moves above planned LONG entry",
            "stop": "2.5 x H1 ATR(14)", "take_profit": "3R",
            "execution": "adverse stop gaps; target at target; stop-first same-candle ambiguity; entry-candle target-only touch ignored",
            "round_trip_cost_rate": config["fee_rate_round_trip"],
            "cooldown": "16 closed H1 candles after exit per coin",
            "selection_note": "Predeclared mirrored LONG hypothesis; train/validation only; holdout not scored.",
            "portfolio_note": "Trade-sequence R diagnostics, not shared-equity portfolio returns.",
        },
    }
