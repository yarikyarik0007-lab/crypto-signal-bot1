"""Position sizing helpers for the personal trading risk manager.

Calculations are estimates for planning only. They do not model exchange lot sizes,
contract multipliers, fees, funding, slippage, liquidation or margin tiers.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class PositionPlan:
    direction: str
    market: str
    entry: float
    stop: float
    capital: float
    risk_pct: float
    risk_amount: float
    stop_distance: float
    stop_distance_pct: float
    quantity: float
    notional: float
    leverage: float
    estimated_margin: float
    max_loss_before_costs: float


def calculate_position_plan(
    *,
    direction: str,
    market: str,
    capital: float,
    risk_pct: float,
    entry: float,
    stop: float,
    leverage: float = 1.0,
) -> PositionPlan:
    """Calculate quantity from account risk and entry-to-stop distance.

    Spot supports LONG only. Perpetual supports LONG and SHORT. Leverage changes
    estimated margin, never the risk-based position quantity.
    """
    direction = str(direction).upper()
    market = str(market).lower()
    try:
        capital, risk_pct, entry, stop, leverage = (
            float(capital), float(risk_pct), float(entry), float(stop), float(leverage)
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("All numeric inputs must be valid numbers") from exc
    values = (capital, risk_pct, entry, stop, leverage)
    if not all(isfinite(v) for v in values):
        raise ValueError("All numeric inputs must be finite")
    if direction not in {"LONG", "SHORT"}:
        raise ValueError("direction must be LONG or SHORT")
    if market not in {"spot", "perpetual"}:
        raise ValueError("market must be spot or perpetual")
    if market == "spot" and direction == "SHORT":
        raise ValueError("Spot sizing supports LONG only")
    if capital <= 0 or entry <= 0 or stop <= 0:
        raise ValueError("capital, entry and stop must be positive")
    if not 0 < risk_pct <= 100:
        raise ValueError("risk_pct must be greater than 0 and at most 100")
    if leverage < 1:
        raise ValueError("leverage must be at least 1")
    if market == "spot" and leverage != 1:
        raise ValueError("Spot leverage must be 1")
    if direction == "LONG" and stop >= entry:
        raise ValueError("LONG stop must be below entry")
    if direction == "SHORT" and stop <= entry:
        raise ValueError("SHORT stop must be above entry")

    distance = abs(entry - stop)
    risk_amount = capital * risk_pct / 100.0
    quantity = risk_amount / distance
    notional = quantity * entry
    margin = notional / leverage
    if not all(isfinite(value) for value in (risk_amount, distance, quantity, notional, margin)):
        raise ValueError("Calculated position values exceed the supported numeric range")
    return PositionPlan(
        direction=direction,
        market=market,
        entry=float(entry),
        stop=float(stop),
        capital=float(capital),
        risk_pct=float(risk_pct),
        risk_amount=risk_amount,
        stop_distance=distance,
        stop_distance_pct=distance / entry * 100.0,
        quantity=quantity,
        notional=notional,
        leverage=float(leverage),
        estimated_margin=margin,
        max_loss_before_costs=risk_amount,
    )



def calculate_reward_targets(
    direction: str,
    entry: float,
    stop: float,
    multiples: tuple[float, ...] = (1.0, 2.0, 3.0),
) -> tuple[float, ...]:
    """Return price targets at fixed R multiples without changing a strategy's own TP."""
    direction = str(direction).upper()
    try:
        entry, stop = float(entry), float(stop)
        levels = tuple(float(value) for value in multiples)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Entry, stop and target multiples must be numeric") from exc
    if direction not in {"LONG", "SHORT"}:
        raise ValueError("Direction must be LONG or SHORT")
    if not isfinite(entry) or not isfinite(stop) or entry <= 0 or stop <= 0:
        raise ValueError("Entry and stop must be finite positive prices")
    risk = entry - stop if direction == "LONG" else stop - entry
    if risk <= 0:
        raise ValueError("Stop is on the wrong side of entry")
    if not levels or any(not isfinite(value) or value <= 0 for value in levels):
        raise ValueError("Target multiples must be finite and positive")
    sign = 1.0 if direction == "LONG" else -1.0
    return tuple(entry + sign * risk * multiple for multiple in levels)
