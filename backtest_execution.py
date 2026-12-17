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
