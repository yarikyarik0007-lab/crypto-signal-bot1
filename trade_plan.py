"""Risk-first trade planning helpers. Pure functions; no exchange orders are placed."""
from __future__ import annotations

import math
from typing import Iterable


def _positive(name: str, value: float) -> float:
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return value


def build_trade_plan(
    direction: str,
    entry: float,
    stop: float,
    targets_r: Iterable[float] = (1.0, 2.0, 3.0),
    allocations: Iterable[float] = (0.40, 0.30, 0.30),
) -> dict:
    """Build TP1/TP2/TP3 at configurable R multiples and partial-close weights."""
    direction = str(direction).upper()
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")
    entry, stop = _positive("entry", entry), _positive("stop", stop)
    risk = entry - stop if direction == "LONG" else stop - entry
    if risk <= 0:
        raise ValueError("stop must be below entry for LONG and above entry for SHORT")

    multiples, weights = tuple(map(float, targets_r)), tuple(map(float, allocations))
    if not multiples or len(multiples) != len(weights):
        raise ValueError("targets_r and allocations must have the same non-zero length")
    if any(not math.isfinite(x) or x <= 0 for x in multiples):
        raise ValueError("target multiples must be finite and positive")
    if tuple(sorted(multiples)) != multiples:
        raise ValueError("target multiples must be ascending")
    if any(not math.isfinite(x) or x <= 0 for x in weights):
        raise ValueError("allocations must be finite and positive")
    if not math.isclose(sum(weights), 1.0, rel_tol=0, abs_tol=1e-8):
        raise ValueError("allocations must sum to 1")

    sign = 1 if direction == "LONG" else -1
    targets = []
    for index, (multiple, weight) in enumerate(zip(multiples, weights), start=1):
        price = entry + sign * risk * multiple
        targets.append({
            "name": f"TP{index}",
            "price": price,
            "r_multiple": multiple,
            "allocation": weight,
            "move_pct": abs(price - entry) / entry * 100,
        })
    return {
        "direction": direction,
        "entry": entry,
        "stop": stop,
        "risk_per_unit": risk,
        "stop_pct": risk / entry * 100,
        "targets": targets,
        "rr_final": multiples[-1],
        "total_target_move_pct": abs(targets[-1]["price"] - entry) / entry * 100,
    }


def calculate_position_size(
    equity: float,
    risk_pct: float,
    entry: float,
    stop: float,
    max_notional_pct: float = 100.0,
) -> dict:
    """Calculate quantity from a cash-risk budget; never assumes leverage."""
    equity = _positive("equity", equity)
    entry, stop = _positive("entry", entry), _positive("stop", stop)
    risk_pct = float(risk_pct)
    max_notional_pct = float(max_notional_pct)
    if not math.isfinite(risk_pct) or not 0 < risk_pct <= 5:
        raise ValueError("risk_pct must be >0 and <=5")
    if not math.isfinite(max_notional_pct) or not 0 < max_notional_pct <= 100:
        raise ValueError("max_notional_pct must be >0 and <=100")
    distance = abs(entry - stop)
    if distance <= 0:
        raise ValueError("entry and stop must differ")

    risk_budget = equity * risk_pct / 100
    raw_qty = risk_budget / distance
    max_notional = equity * max_notional_pct / 100
    max_qty = max_notional / entry
    quantity = min(raw_qty, max_qty)
    actual_risk = quantity * distance
    return {
        "equity": equity,
        "risk_budget": risk_budget,
        "quantity": quantity,
        "notional": quantity * entry,
        "actual_risk": actual_risk,
        "actual_risk_pct": actual_risk / equity * 100,
        "capped_by_notional": quantity < raw_qty,
    }


def entry_is_still_valid(
    planned_entry: float,
    current_price: float,
    max_deviation_pct: float = 0.25,
) -> bool:
    """Prevent chasing a move after the planned entry has been left behind."""
    planned_entry = _positive("planned_entry", planned_entry)
    current_price = _positive("current_price", current_price)
    max_deviation_pct = float(max_deviation_pct)
    if not math.isfinite(max_deviation_pct) or max_deviation_pct < 0:
        raise ValueError("max_deviation_pct must be finite and non-negative")
    return abs(current_price - planned_entry) / planned_entry * 100 <= max_deviation_pct
