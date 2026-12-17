"""Pure helpers for safe trigger-entry signal lifecycle."""
from __future__ import annotations
import math


def quote_is_waiting_for_trigger(
    direction: str, entry: float, current: float, max_deviation_pct: float = 0.6
) -> tuple[bool, str]:
    """True only while price remains on the pre-trigger side and close enough."""
    direction = str(direction).upper()
    entry, current, max_deviation_pct = float(entry), float(current), float(max_deviation_pct)
    if direction not in ("LONG", "SHORT"):
        return False, "INVALID_DIRECTION"
    if (not all(math.isfinite(v) for v in (entry, current, max_deviation_pct))
            or entry <= 0 or current <= 0 or max_deviation_pct < 0):
        return False, "INVALID_QUOTE"
    if direction == "LONG":
        if current >= entry:
            return False, "TRIGGER_ALREADY_CROSSED"
        deviation = (entry - current) / entry * 100
    else:
        if current <= entry:
            return False, "TRIGGER_ALREADY_CROSSED"
        deviation = (current - entry) / entry * 100
    if deviation > max_deviation_pct:
        return False, "PRICE_MOVED_TOO_FAR"
    return True, "WAITING_FOR_TRIGGER"


def candle_triggers_entry(direction: str, entry: float, candle: dict) -> bool:
    """Detect intrabar trigger; reject candles that gapped through the trigger."""
    direction = str(direction).upper()
    try:
        entry = float(entry)
        open_price, high, low = (float(candle[k]) for k in ("o", "h", "l"))
    except (KeyError, TypeError, ValueError):
        return False
    values = (entry, open_price, high, low)
    if (direction not in ("LONG", "SHORT")
            or not all(math.isfinite(v) and v > 0 for v in values)
            or low > min(open_price, high) or high < max(open_price, low)):
        return False
    if direction == "LONG":
        return open_price <= entry <= high
    return low <= entry <= open_price


async def ensure_signal_lifecycle_schema(conn) -> None:
    """Idempotent PostgreSQL migration for pending-entry signal tracking."""
    await conn.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS signal_candle_time BIGINT")
    await conn.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ")
    await conn.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS activated_at TIMESTAMPTZ")
    await conn.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS telegram_message_id BIGINT")


def candle_touched_trigger(direction: str, entry: float, candle: dict) -> bool:
    """Detect any high/low touch after signal creation, including a gap through entry."""
    direction = str(direction).upper()
    try:
        entry = float(entry)
        high = float(candle["h"])
        low = float(candle["l"])
    except (KeyError, TypeError, ValueError):
        return False
    if direction not in ("LONG", "SHORT") or not all(
        math.isfinite(v) and v > 0 for v in (entry, high, low)
    ):
        return False
    return high >= entry if direction == "LONG" else low <= entry


def candle_gapped_through_entry(direction: str, entry: float, candle: dict) -> bool:
    """Return true when a candle opens beyond the trigger, so chasing is avoided."""
    direction = str(direction).upper()
    try:
        entry = float(entry)
        open_price = float(candle["o"])
    except (KeyError, TypeError, ValueError):
        return False
    if direction not in ("LONG", "SHORT") or not all(
        math.isfinite(v) and v > 0 for v in (entry, open_price)
    ):
        return False
    return open_price > entry if direction == "LONG" else open_price < entry
