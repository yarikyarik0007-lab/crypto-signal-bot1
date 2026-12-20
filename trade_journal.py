"""Pure helpers for recording manually managed trades."""
from __future__ import annotations

import math


def parse_positive_price(value: str) -> float | None:
    """Parse a positive finite price; accepts decimal comma or dot."""
    try:
        normalized = str(value).strip().replace(" ", "").replace(",", ".")
        price = float(normalized)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def calculate_realized_r(direction: str, entry: float, exit_price: float, stop: float) -> float | None:
    """Calculate gross realized R using the original signal stop as 1R."""
    try:
        entry, exit_price, stop = float(entry), float(exit_price), float(stop)
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(x) and x > 0 for x in (entry, exit_price, stop)):
        return None
    direction = str(direction).upper()
    if direction == "LONG":
        risk = entry - stop
        reward = exit_price - entry
    elif direction == "SHORT":
        risk = stop - entry
        reward = entry - exit_price
    else:
        return None
    if risk <= 0:
        return None
    return reward / risk
