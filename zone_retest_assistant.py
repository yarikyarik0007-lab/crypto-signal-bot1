"""CRYPTO DESK zone/retest assistant prototype.

Research-only module. It is intentionally not imported by bot.py or strategy.py.
Inputs must contain CLOSED candles only; higher timeframes are selected by close time.
No score or probability is produced.
"""
from __future__ import annotations

from math import isfinite
from typing import Any

from support_zones import analyze_support_resistance

M15_MS = 15 * 60 * 1000
H1_MS = 60 * 60 * 1000
H4_MS = 4 * H1_MS


def _num(value: Any) -> bool:
    try:
        return isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    result = sum(values[:period]) / period
    alpha = 2.0 / (period + 1)
    for value in values[period:]:
        result += (value - result) * alpha
    return result


def _atr(candles: list[dict], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        trs.append(max(float(c["h"]) - float(c["l"]),
                       abs(float(c["h"]) - float(p["c"])),
                       abs(float(c["l"]) - float(p["c"]))))
    value = sum(trs[:period]) / period
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
    return value


def _validate(candles: list[dict], interval_ms: int, minimum: int, tail: int) -> str | None:
    if not isinstance(candles, list) or len(candles) < minimum:
        return "недостаточно закрытых свечей"
    required = ("t", "o", "h", "l", "c", "v")
    window = candles[-tail:]
    for candle in window:
        if not isinstance(candle, dict) or any(not _num(candle.get(k)) for k in required):
            return "в данных есть некорректная свеча"
        t, o, h, low, close, volume = (float(candle[k]) for k in required)
        if not t.is_integer() or int(t) % interval_ms:
            return "временные метки не выровнены по таймфрейму"
        if h < low or h < max(o, close) or low > min(o, close) or volume < 0:
            return "некорректные OHLC или объём свечи"
    times = [int(c["t"]) for c in window]
    if any(b <= a for a, b in zip(times, times[1:])):
        return "дубликат или нарушение порядка свечей"
    if any(b - a != interval_ms for a, b in zip(times, times[1:])):
        return "пропуск свечей в рабочем окне"
    return None


def _trend(candles: list[dict]) -> str | None:
    closes = [float(c["c"]) for c in candles[-120:]]
    fast, slow = _ema(closes, 20), _ema(closes, 50)
    if fast is None or slow is None:
        return None
    if fast > slow and closes[-1] > slow:
        return "LONG"
    if fast < slow and closes[-1] < slow:
        return "SHORT"
    return None


def _rejection(candle: dict, direction: str) -> bool:
    o, h, low, close = (float(candle[k]) for k in ("o", "h", "l", "c"))
    span = h - low
    if span <= 0:
        return False
    body = abs(close - o) / span
    close_position = (close - low) / span
    if body < 0.35:
        return False
    return close > o and close_position >= 0.65 if direction == "LONG" else (
        close < o and close_position <= 0.35
    )


def _result(state: str, direction: str | None, reasons: list[str], **extra) -> dict:
    return {"state": state, "direction": direction, "reasons": reasons,
            "score": None, "probability": None, **extra}


def _closed_asof(candles: list[dict], interval_ms: int, cutoff_ms: int) -> list[dict]:
    """Keep only bars whose close time is at or before the M15 close."""
    return [
        c for c in candles
        if not isinstance(c, dict) or not _num(c.get("t"))
        or int(float(c["t"])) + interval_ms <= cutoff_ms
    ]


def analyze_zone_retest(
    m15: list[dict], h1: list[dict], h4: list[dict], *, max_zone_distance_pct: float = 0.008,
    min_zone_strength: int = 55, min_room_r: float = 2.0,
) -> dict:
    """Return NO_TRADE / WAIT_RETEST / WAIT_CONFIRMATION / LONG / SHORT / CANCELLED.

    m15 must end with the latest CLOSED M15 candle. H1/H4 inputs may contain
    newer forming candles; these are discarded using candle close timestamps.
    """
    if not isinstance(m15, list) or not m15:
        return _result("NO_TRADE", None, ["нет закрытых свечей 15м"])
    if not isinstance(m15[-1], dict) or not _num(m15[-1].get("t")):
        return _result("NO_TRADE", None, ["некорректная временная метка 15м"])

    cutoff_ms = int(m15[-1]["t"]) + M15_MS
    h1_closed = _closed_asof(h1, H1_MS, cutoff_ms) if isinstance(h1, list) else []
    h4_closed = _closed_asof(h4, H4_MS, cutoff_ms) if isinstance(h4, list) else []

    # Validate the complete H1 lookback used to construct zones and the H4/H1
    # history used by trend calculations, not merely a short trailing fragment.
    for data, interval, minimum, tail in (
        (m15, M15_MS, 30, 32),
        (h1_closed, H1_MS, 50, 240),
        (h4_closed, H4_MS, 50, 120),
    ):
        error = _validate(data, interval, minimum, tail)
        if error:
            return _result("NO_TRADE", None, [error])

    expected_h1_open = (cutoff_ms // H1_MS) * H1_MS - H1_MS
    expected_h4_open = (cutoff_ms // H4_MS) * H4_MS - H4_MS
    if int(h1_closed[-1]["t"]) != expected_h1_open or int(h4_closed[-1]["t"]) != expected_h4_open:
        return _result("NO_TRADE", None, [
            "нет последних полностью закрытых 1ч/4ч свечей на момент закрытия 15м"
        ])

    trend4, trend1 = _trend(h4_closed), _trend(h1_closed)
    if not trend4 or trend4 != trend1:
        return _result("NO_TRADE", None, ["тренды 4ч и 1ч не совпадают; вход запрещён"])
    direction = trend4
    price = float(m15[-1]["c"])

    zone_data = analyze_support_resistance(h1_closed[-240:], direction=direction, lookback=240)
    zones = zone_data.get("supports" if direction == "LONG" else "resistances", [])
    eligible = [
        z for z in zones
        if int(z.get("strength", 0)) >= min_zone_strength
        and int(z.get("touches", 0)) >= 2
        and ((z["center"] <= price) if direction == "LONG" else (z["center"] >= price))
        and abs(price - float(z["center"])) / price <= max_zone_distance_pct
    ]
    if not eligible:
        return _result("NO_TRADE", direction, ["рядом нет подтверждённой зоны с повторными реакциями"],
                       market_context={"4h": trend4, "1h": trend1})
    zone = min(eligible, key=lambda z: abs(price - float(z["center"])))
    lower, upper, center = map(float, (zone["lower"], zone["upper"], zone["center"]))
    atr = _atr(m15[-32:])
    if not atr or not isfinite(atr):
        return _result("NO_TRADE", direction, ["не удалось рассчитать ATR 15м"])

    last_four = m15[-4:]
    touched = any(float(c["l"]) <= upper and float(c["h"]) >= lower for c in last_four)
    broken = (price < lower - 0.25 * atr) if direction == "LONG" else (price > upper + 0.25 * atr)
    distance_from_zone = max(0.0, price - upper) if direction == "LONG" else max(0.0, lower - price)
    zone_view = {"lower": lower, "upper": upper, "center": center,
                 "touches": int(zone["touches"]), "strength": int(zone["strength"])}
    if broken:
        return _result("CANCELLED", direction, ["зона пробита и закрытие закрепилось за её границей"],
                       zone=zone_view, invalidation="закрепление за дальней границей зоны")
    if not touched:
        return _result("WAIT_RETEST", direction, ["старший тренд совпадает; ждём возврат цены в зону"],
                       zone=zone_view, market_context={"4h": trend4, "1h": trend1})
    if not _rejection(m15[-1], direction):
        return _result("WAIT_CONFIRMATION", direction, ["зона протестирована; ждём закрытую свечу отвержения"],
                       zone=zone_view, market_context={"4h": trend4, "1h": trend1})

    avg_volume = sum(float(c["v"]) for c in m15[-21:-1]) / 20
    volume_ratio = float(m15[-1]["v"]) / avg_volume if avg_volume > 0 else 0.0
    if volume_ratio < 1.1:
        return _result("WAIT_CONFIRMATION", direction, ["отскок есть, но объём ниже 1,1× среднего"],
                       zone=zone_view, volume_ratio=round(volume_ratio, 2))
    if distance_from_zone / price > 0.006:
        return _result("CANCELLED", direction, ["цена ушла от зоны: вход означал бы погоню за движением"],
                       zone=zone_view, invalidation="не входить по ушедшей цене")

    entry = price
    buffer = 0.25 * atr
    stop = lower - buffer if direction == "LONG" else upper + buffer
    risk = abs(entry - stop)
    if risk <= 0 or risk / entry > 0.03:
        return _result("NO_TRADE", direction, ["стоп слишком широк для аккуратного входа"],
                       zone=zone_view, stop=stop)

    opposing = zone_data.get("resistances" if direction == "LONG" else "supports", [])
    obstacles = []
    for candidate in opposing:
        edge = float(candidate["lower"] if direction == "LONG" else candidate["upper"])
        room = edge - entry if direction == "LONG" else entry - edge
        if room > 0:
            obstacles.append((room, edge))
    if obstacles:
        room, obstacle = min(obstacles, key=lambda item: item[0])
        if room / risk < min_room_r:
            return _result("NO_TRADE", direction, ["до встречной зоны недостаточно пространства для цели 2R"],
                           zone=zone_view, opposing_zone_edge=obstacle,
                           available_room_r=round(room / risk, 2))

    take = entry + (2 * risk if direction == "LONG" else -2 * risk)
    max_deviation = 0.25 * atr
    return _result(
        direction, direction,
        ["4ч и 1ч смотрят в одну сторону", "найдена зона с повторными реакциями",
         "15м подтвердил ретест закрытой свечой", f"объём {volume_ratio:.2f}× среднего",
         "цена ещё не ушла далеко от зоны"],
        zone=zone_view, entry_reference=entry, stop=stop, take_profit=take,
        risk_per_unit=risk, rr=2.0, volume_ratio=round(volume_ratio, 2),
        atr_15m=atr, max_entry_deviation=max_deviation,
        entry_rule="вход только на следующей свече; если open отклонился от entry_reference более чем на max_entry_deviation — пропустить",
        invalidation="закрытие 15м за дальней границей зоны с буфером 0,25 ATR",
        opposing_zone_edge=min(obstacles, key=lambda item: item[0])[1] if obstacles else None,
    )
