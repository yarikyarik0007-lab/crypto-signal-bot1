"""Pure helpers for recording manually managed trades."""
from __future__ import annotations

import math
from dataclasses import dataclass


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



@dataclass(frozen=True)
class RealizedPnl:
    gross_pnl_usd: float
    entry_fee_usd: float
    exit_fee_usd: float
    funding_fee_usd: float
    net_pnl_usd: float
    pnl_pct_of_capital: float


def calculate_realized_pnl(
    direction: str,
    entry: float,
    exit_price: float,
    quantity: float,
    capital: float,
    entry_fee_usd: float = 0.0,
    exit_fee_usd: float = 0.0,
    funding_fee_usd: float = 0.0,
) -> RealizedPnl:
    """Calculate net PnL for a linear USDT-quoted position.

    Fees are non-negative costs; funding_fee_usd may be negative for a rebate.
    Percentage is measured against account capital, not margin or notional.
    """
    direction = str(direction).upper()
    try:
        entry, exit_price, quantity, capital, entry_fee_usd, exit_fee_usd, funding_fee_usd = (
            float(v) for v in (
                entry, exit_price, quantity, capital,
                entry_fee_usd, exit_fee_usd, funding_fee_usd,
            )
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("PnL inputs must be valid numbers") from exc
    values = (entry, exit_price, quantity, capital, entry_fee_usd, exit_fee_usd, funding_fee_usd)
    if not all(math.isfinite(v) for v in values):
        raise ValueError("PnL inputs must be finite")
    if direction not in {"LONG", "SHORT"}:
        raise ValueError("direction must be LONG or SHORT")
    if min(entry, exit_price, quantity, capital) <= 0:
        raise ValueError("Entry, exit, quantity and capital must be positive")
    if entry_fee_usd < 0 or exit_fee_usd < 0:
        raise ValueError("Trading fees cannot be negative")
    gross = (exit_price - entry) * quantity
    if direction == "SHORT":
        gross = -gross
    net = gross - entry_fee_usd - exit_fee_usd - funding_fee_usd
    pnl_pct = net / capital * 100.0
    if not all(math.isfinite(v) for v in (gross, net, pnl_pct)):
        raise ValueError("Calculated PnL exceeds the supported numeric range")
    return RealizedPnl(
        gross_pnl_usd=gross,
        entry_fee_usd=entry_fee_usd,
        exit_fee_usd=exit_fee_usd,
        funding_fee_usd=funding_fee_usd,
        net_pnl_usd=net,
        pnl_pct_of_capital=pnl_pct,
    )



def classify_trade_price_state(
    direction: str,
    entry: float,
    stop: float,
    take_profit: float,
    current_price: float,
    proximity_r: float = 0.25,
) -> str:
    """Classify a manual position's live price relative to stop/target; never closes it."""
    direction = str(direction).upper()
    try:
        entry, stop, take_profit, current_price, proximity_r = (
            float(value) for value in (entry, stop, take_profit, current_price, proximity_r)
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Trade monitoring values must be numeric") from exc
    values = (entry, stop, take_profit, current_price, proximity_r)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Trade monitoring values must be finite")
    if min(entry, stop, take_profit, current_price) <= 0 or proximity_r <= 0:
        raise ValueError("Prices and proximity threshold must be positive")
    if direction == "LONG":
        if not stop < entry < take_profit:
            raise ValueError("LONG requires stop < entry < take profit")
        if current_price <= stop:
            return "STOP_HIT"
        if current_price >= take_profit:
            return "TARGET_HIT"
    elif direction == "SHORT":
        if not stop > entry > take_profit:
            raise ValueError("SHORT requires stop > entry > take profit")
        if current_price >= stop:
            return "STOP_HIT"
        if current_price <= take_profit:
            return "TARGET_HIT"
    else:
        raise ValueError("Direction must be LONG or SHORT")

    risk = abs(entry - stop)
    reward = abs(take_profit - entry)
    if abs(current_price - stop) <= risk * proximity_r:
        return "NEAR_STOP"
    if abs(current_price - take_profit) <= reward * proximity_r:
        return "NEAR_TARGET"
    return "CLEAR"



def format_journal_outcome(
    strategy_r: float | None,
    realized_r: float | None,
    pnl_usd: float | None,
    pnl_pct: float | None,
) -> str:
    """Label strategy outcome separately from the user's manually recorded trade."""
    parts = []
    for value, label in ((strategy_r, "стратегия"), (realized_r, "твой результат")):
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(number):
            parts.append(f" · {label}: {number:+.2f}R")
    if pnl_usd is not None and pnl_pct is not None:
        try:
            usd, pct = float(pnl_usd), float(pnl_pct)
        except (TypeError, ValueError, OverflowError):
            usd = pct = math.nan
        if math.isfinite(usd) and math.isfinite(pct):
            parts.append(f" · PnL {usd:+.2f} USDT ({pct:+.2f}%)")
    return "".join(parts)
