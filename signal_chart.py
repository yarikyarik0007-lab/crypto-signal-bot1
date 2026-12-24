"""Compact automatic technical chart renderer for Telegram signal posts.

Uses closed BingX OHLCV candles only. The image is an original chart, not a
TradingView screenshot. Automatically overlays S/R zones, Fibonacci,
EMA20/50, volume, RSI and the signal's entry/SL/TP levels.
"""
from __future__ import annotations

from io import BytesIO
import math

from PIL import Image, ImageDraw, ImageFont

from risk_manager import calculate_reward_targets


WIDTH, HEIGHT = 1200, 760
LEFT, RIGHT, TOP, BOTTOM = 72, 1080, 88, 500


def _ema(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    value = sum(values[:period]) / period
    result[period - 1] = value
    multiplier = 2 / (period + 1)
    for index in range(period, len(values)):
        value = (values[index] - value) * multiplier + value
        result[index] = value
    return result


def _pivot_levels(candles: list[tuple[float, float, float, float, float]]) -> tuple[list[float], list[float]]:
    supports: list[float] = []
    resistances: list[float] = []
    # Confirmed local extrema from the closed-candle window.
    for index in range(2, len(candles) - 2):
        high = candles[index][1]
        low = candles[index][2]
        window = candles[index - 2:index + 3]
        if high >= max(item[1] for item in window):
            resistances.append(high)
        if low <= min(item[2] for item in window):
            supports.append(low)

    def cluster(values: list[float]) -> list[float]:
        if not values:
            return []
        values = sorted(values)
        groups: list[list[float]] = [[values[0]]]
        for value in values[1:]:
            if abs(value - groups[-1][-1]) / max(value, 1e-12) <= 0.003:
                groups[-1].append(value)
            else:
                groups.append([value])
        return sorted((sum(group) / len(group) for group in groups),
                      key=lambda value: len([x for x in values if abs(x - value) / max(value, 1e-12) <= 0.003]),
                      reverse=True)[:3]

    return cluster(supports), cluster(resistances)


def render_signal_chart(
    candles: list[dict],
    coin: str,
    direction: str,
    entry: float,
    stop: float,
) -> bytes:
    """Render a PNG with automatic S/R, Fibonacci, EMA, volume, RSI and trade levels."""
    if len(candles) < 20:
        raise ValueError("At least 20 candles are required")
    direction = str(direction).upper()
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")
    entry, stop = float(entry), float(stop)
    if not all(math.isfinite(value) and value > 0 for value in (entry, stop)):
        raise ValueError("Entry and stop must be finite positive prices")
    if (direction == "LONG" and stop >= entry) or (direction == "SHORT" and stop <= entry):
        raise ValueError("Stop is on the wrong side of entry")

    clean = []
    for candle in candles[-80:]:
        try:
            values = tuple(float(candle[key]) for key in ("o", "h", "l", "c", "v"))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid OHLCV candle") from exc
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Candle values must be finite")
        o, high, low, close, volume = values
        if min(o, high, low, close) <= 0 or volume < 0 or low > min(o, close) or high < max(o, close):
            raise ValueError("Invalid OHLCV candle geometry")
        clean.append((o, high, low, close, volume))
    if len(clean) < 20:
        raise ValueError("At least 20 valid candles are required")

    closes = [c[3] for c in clean]
    highs = [c[1] for c in clean]
    lows = [c[2] for c in clean]
    ema20, ema50 = _ema(closes, 20), _ema(closes, 50)
    from support_zones import analyze_support_resistance
    zone_data = analyze_support_resistance(candles[-240:], direction=direction, lookback=240)
    supports = zone_data.get("supports", [])
    resistances = zone_data.get("resistances", [])
    fibs = [(item["ratio"], item["price"]) for item in zone_data.get("fib", [])]

    targets = calculate_reward_targets(direction, entry, stop)
    trade_levels = [("STOP", stop, "#ef5350"), ("ENTRY", entry, "#42a5f5")]
    trade_levels.extend((f"TP{i}", price, color) for i, (price, color) in enumerate(
        zip(targets, ("#26a69a", "#00c853", "#8bc34a")), start=1
    ))

    plotted_prices = [v for c in clean for v in (c[1], c[2])]
    plotted_prices.extend(v for _, v, _ in trade_levels)
    plotted_prices.extend(z["center"] for z in supports)
    plotted_prices.extend(z["center"] for z in resistances)
    plotted_prices.extend(v for _, v in fibs)
    plotted_prices.extend(v for v in (ema20[-1], ema50[-1]) if v is not None)
    low_price, high_price = min(plotted_prices), max(plotted_prices)
    padding = max((high_price - low_price) * 0.09, high_price * 0.001)
    low_price -= padding
    high_price += padding

    image = Image.new("RGB", (WIDTH, HEIGHT), "#101820")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    small = ImageFont.load_default()

    def y_of(price: float) -> int:
        return int(BOTTOM - (price - low_price) / (high_price - low_price) * (BOTTOM - TOP))

    draw.text((LEFT, 22), f"CRYPTO DESK  |  {str(coin).upper()}/USDT  |  15m  |  {direction}",
              fill="#f2f5f7", font=font)
    draw.text((LEFT, 44), "BingX closed candles · multi-touch S/R · Fibonacci · EMA20/50",
              fill="#9eacb8", font=small)

    # Horizontal price grid.
    for tick in range(6):
        y = TOP + tick * (BOTTOM - TOP) // 5
        price = high_price - tick * (high_price - low_price) / 5
        draw.line((LEFT, y, RIGHT, y), fill="#263642", width=1)
        draw.text((RIGHT + 10, y - 5), f"{price:.6g}", fill="#aebbc4", font=small)

    # Support/resistance zones: 0.3% band around clustered pivot prices.
    for label, values, color in (("SUP", supports, "#174b43"), ("RES", resistances, "#5b3035")):
        for index, zone in enumerate(values, start=1):
            y1, y2 = y_of(zone["upper"]), y_of(zone["lower"])
            draw.rectangle((LEFT, min(y1, y2), RIGHT, max(y1, y2)), fill=color)
            draw.text((LEFT + 5, min(y1, y2) + 2),
                      f"{label}{index} · S{zone['strength']} · {zone['touches']}x",
                      fill="#e2e8ec", font=small)

    # Fibonacci retracement guides.
    for ratio, price in fibs:
        y = y_of(price)
        draw.line((LEFT, y, RIGHT, y), fill="#a78bfa", width=1)
        draw.text((LEFT + 52, y - 10), f"FIB {ratio:.3f}", fill="#c4b5fd", font=small)

    # Candles.
    plot_width = RIGHT - LEFT
    slot = plot_width / len(clean)
    body_width = max(3, int(slot * 0.58))
    max_volume = max(c[4] for c in clean) or 1
    volume_top, volume_bottom = 650, 710
    for index, (o, high, low, close, volume) in enumerate(clean):
        x = int(LEFT + (index + 0.5) * slot)
        color = "#26a69a" if close >= o else "#ef5350"
        draw.line((x, y_of(high), x, y_of(low)), fill=color, width=2)
        y_open, y_close = y_of(o), y_of(close)
        draw.rectangle((x - body_width // 2, min(y_open, y_close),
                        x + body_width // 2, max(y_open, y_close) + 1), fill=color)
        vh = int((volume / max_volume) * (volume_bottom - volume_top))
        draw.rectangle((x - body_width // 2, volume_bottom - vh,
                        x + body_width // 2, volume_bottom), fill=color)

    # EMA overlays.
    for series, color, label in ((ema20, "#fbbf24", "EMA20"), (ema50, "#38bdf8", "EMA50")):
        previous = None
        for index, value in enumerate(series):
            if value is None:
                continue
            point = (int(LEFT + (index + 0.5) * slot), y_of(value))
            if previous is not None:
                draw.line((previous[0], previous[1], point[0], point[1]), fill=color, width=2)
            previous = point
        if series[-1] is not None:
            draw.text((RIGHT - 120, TOP + (18 if label == "EMA20" else 34)),
                      f"{label} {series[-1]:.6g}", fill=color, font=small)

    # Entry, stop and target levels are drawn last to remain visible.
    for label, price, color in trade_levels:
        y = y_of(price)
        draw.line((LEFT, y, RIGHT, y), fill=color, width=2)
        draw.rounded_rectangle((RIGHT - 78, y - 11, RIGHT, y + 11), radius=4, fill=color)
        draw.text((RIGHT - 72, y - 6), label, fill="#071016", font=small)

    # RSI(14) panel.
    rsi_top, rsi_bottom = 535, 615
    for level in (30, 50, 70):
        y = int(rsi_bottom - level / 100 * (rsi_bottom - rsi_top))
        draw.line((LEFT, y, RIGHT, y), fill="#263642", width=1)
        draw.text((RIGHT + 10, y - 5), str(level), fill="#9eacb8", font=small)
    draw.text((LEFT, 516), "RSI 14", fill="#9eacb8", font=small)
    rsi_values: list[float | None] = [None] * len(closes)
    if len(closes) > 14:
        changes = [closes[index] - closes[index - 1] for index in range(1, len(closes))]
        avg_gain = sum(max(value, 0.0) for value in changes[:14]) / 14
        avg_loss = sum(max(-value, 0.0) for value in changes[:14]) / 14
        rsi_values[14] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
        for index in range(14, len(changes)):
            change = changes[index]
            avg_gain = (avg_gain * 13 + max(change, 0.0)) / 14
            avg_loss = (avg_loss * 13 + max(-change, 0.0)) / 14
            rsi_values[index + 1] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    previous = None
    for index, value in enumerate(rsi_values):
        if value is None:
            continue
        point = (int(LEFT + (index + 0.5) * slot),
                 int(rsi_bottom - value / 100 * (rsi_bottom - rsi_top)))
        if previous is not None:
            draw.line((previous[0], previous[1], point[0], point[1]), fill="#c4b5fd", width=2)
        previous = point

    # Volume and compact live context.
    volumes = [c[4] for c in clean]
    average_volume = sum(volumes[-21:-1]) / min(20, len(volumes[-21:-1])) if len(volumes) > 1 else 0
    volume_ratio = volumes[-1] / average_volume if average_volume else 0
    draw.text((LEFT, 632), f"VOLUME  |  last / avg20: {volume_ratio:.2f}x",
              fill="#9eacb8", font=small)
    draw.text((LEFT, 720), "Automatic zones are technical references, not guaranteed support/resistance.",
              fill="#9eacb8", font=small)

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
