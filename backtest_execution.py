"""Conservative, gap-aware execution model for historical candle backtests."""
from __future__ import annotations

import math


def resolve_exit(direction, entry, stop, take, candle, *, fee_rate=0.0012):
    """Return (WIN|LOSS, net_R, exit_price), or None when neither level is hit.

    Opening gaps are processed before intrabar extremes. A stop-market exits at
    the adverse open when price has crossed the stop. A take-profit is filled
    at its target (conservative, without assuming price improvement). If both
    levels are touched inside one candle, stop-first is retained.
    """
    direction = str(direction).upper()
    try:
        entry, stop, take, fee_rate = map(float, (entry, stop, take, fee_rate))
        open_price, high, low = (float(candle[k]) for k in ("o", "h", "l"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None

    values = (entry, stop, take, fee_rate, open_price, high, low)
    if (direction not in ("LONG", "SHORT")
            or not all(math.isfinite(v) for v in values)
            or min(entry, stop, take, open_price, high, low) <= 0
            or fee_rate < 0
            or low > min(open_price, high)
            or high < max(open_price, low)):
        return None

    if direction == "LONG":
        if not take > entry > stop:
            return None
        risk = entry - stop
        if open_price <= stop:
            status, exit_price = "LOSS", open_price
        elif open_price >= take:
            status, exit_price = "WIN", take
        else:
            hit_stop, hit_take = low <= stop, high >= take
            if not (hit_stop or hit_take):
                return None
            status, exit_price = ("LOSS", stop) if hit_stop else ("WIN", take)
        gross_r = (exit_price - entry) / risk
    else:
        if not stop > entry > take:
            return None
        risk = stop - entry
        if open_price >= stop:
            status, exit_price = "LOSS", open_price
        elif open_price <= take:
            status, exit_price = "WIN", take
        else:
            hit_stop, hit_take = high >= stop, low <= take
            if not (hit_stop or hit_take):
                return None
            status, exit_price = ("LOSS", stop) if hit_stop else ("WIN", take)
        gross_r = (entry - exit_price) / risk

    net_r = round(gross_r - fee_rate * entry / risk, 2)
    return status, net_r, exit_price


def find_entry_trigger(direction, entry, candles, start_index, *, max_wait_candles=2):
    """Find a live-like trigger within the 30m window; cancel on a gap through."""
    from signal_lifecycle import candle_gapped_through_entry, candle_triggers_entry

    try:
        start_index = int(start_index)
        max_wait_candles = int(max_wait_candles)
        entry = float(entry)
    except (TypeError, ValueError, OverflowError):
        return None
    if start_index < 0 or max_wait_candles <= 0 or not math.isfinite(entry) or entry <= 0:
        return None

    for index in range(start_index, min(start_index + max_wait_candles, len(candles))):
        candle = candles[index]
        if candle_gapped_through_entry(direction, entry, candle):
            return None
        if candle_triggers_entry(direction, entry, candle):
            return index
    return None
