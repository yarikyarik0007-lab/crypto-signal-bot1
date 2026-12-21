"""Compact TradingView-inspired candlestick chart renderer for Telegram signal posts.

This is an original chart generated from BingX candle data, not a TradingView screenshot.
"""
from __future__ import annotations

from io import BytesIO
import math

from PIL import Image, ImageDraw, ImageFont

from risk_manager import calculate_reward_targets


WIDTH, HEIGHT = 1200, 720
LEFT, RIGHT, TOP, BOTTOM = 72, 1080, 72, 500


def render_signal_chart(
    candles: list[dict],
    coin: str,
    direction: str,
    entry: float,
    stop: float,
) -> bytes:
    """Render a PNG with candles, volume, entry, stop and 1R/2R/3R targets."""
    if len(candles) < 10:
        raise ValueError("At least 10 candles are required")
    direction = str(direction).upper()
    targets = calculate_reward_targets(direction, entry, stop)
    clean = []
    for candle in candles[-80:]:
        try:
            values = tuple(float(candle[key]) for key in ("o", "h", "l", "c", "v"))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid OHLCV candle") from exc
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Candle values must be finite")
        o, h, low, close, volume = values
        if min(o, h, low, close) <= 0 or volume < 0 or low > min(o, close) or h < max(o, close):
            raise ValueError("Invalid OHLCV candle geometry")
        clean.append((o, h, low, close, volume))
    if len(clean) < 10:
        raise ValueError("At least 10 valid candles are required")

    levels = [("STOP", float(stop), "#ef5350"),
              ("ENTRY", float(entry), "#42a5f5")]
    levels.extend((f"TP{i}", price, color) for i, (price, color) in enumerate(
        zip(targets, ("#26a69a", "#00c853", "#8bc34a")), start=1
    ))
    low_price = min([c[2] for c in clean] + [v for _, v, _ in levels])
    high_price = max([c[1] for c in clean] + [v for _, v, _ in levels])
    padding = max((high_price - low_price) * 0.08, high_price * 0.001)
    low_price -= padding
    high_price += padding

    image = Image.new("RGB", (WIDTH, HEIGHT), "#101820")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    small = ImageFont.load_default()
    draw.text((LEFT, 24), f"BINGX  |  {str(coin).upper()}/USDT  |  15m  |  {direction}",
              fill="#f2f5f7", font=font)
    draw.text((LEFT, 46), "Original candle chart · not a TradingView screenshot",
              fill="#9eacb8", font=small)

    def y_of(price: float) -> int:
        return int(BOTTOM - (price - low_price) / (high_price - low_price) * (BOTTOM - TOP))

    for tick in range(6):
        y = TOP + tick * (BOTTOM - TOP) // 5
        price = high_price - tick * (high_price - low_price) / 5
        draw.line((LEFT, y, RIGHT, y), fill="#263642", width=1)
        draw.text((RIGHT + 10, y - 5), f"{price:.6g}", fill="#aebbc4", font=small)

    # Target/entry/stop levels are computed from the original entry-stop distance.
    for label, price, color in levels:
        y = y_of(price)
        draw.line((LEFT, y, RIGHT, y), fill=color, width=2)
        draw.rounded_rectangle((RIGHT - 78, y - 11, RIGHT, y + 11), radius=4, fill=color)
        draw.text((RIGHT - 72, y - 6), label, fill="#071016", font=small)

    plot_width = RIGHT - LEFT
    slot = plot_width / len(clean)
    body_width = max(3, int(slot * 0.58))
    max_volume = max(c[4] for c in clean) or 1
    volume_top = 630
    volume_bottom = 690
    for index, (o, h, low, close, volume) in enumerate(clean):
        x = int(LEFT + (index + 0.5) * slot)
        color = "#26a69a" if close >= o else "#ef5350"
        draw.line((x, y_of(h), x, y_of(low)), fill=color, width=2)
        y_open, y_close = y_of(o), y_of(close)
        draw.rectangle((x - body_width // 2, min(y_open, y_close),
                        x + body_width // 2, max(y_open, y_close) + 1), fill=color)
        vh = int((volume / max_volume) * (volume_bottom - volume_top))
        draw.rectangle((x - body_width // 2, volume_bottom - vh,
                        x + body_width // 2, volume_bottom), fill=color)

    # Wilder RSI(14) sub-panel, aligned to the same candle slots.
    rsi_top, rsi_bottom = 525, 600
    for level in (30, 50, 70):
        y = int(rsi_bottom - level / 100 * (rsi_bottom - rsi_top))
        draw.line((LEFT, y, RIGHT, y), fill="#263642", width=1)
        draw.text((RIGHT + 10, y - 5), str(level), fill="#9eacb8", font=small)
    draw.text((LEFT, 505), "RSI 14", fill="#9eacb8", font=small)
    closes = [c[3] for c in clean]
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
        x = int(LEFT + (index + 0.5) * slot)
        y = int(rsi_bottom - value / 100 * (rsi_bottom - rsi_top))
        if previous is not None:
            draw.line((previous[0], previous[1], x, y), fill="#ab8cff", width=2)
        previous = (x, y)

    draw.text((LEFT, 628), "VOLUME", fill="#9eacb8", font=small)
    draw.text((LEFT, 695), f"Bars shown: {len(clean)}  |  Levels: 1R / 2R / 3R",
              fill="#9eacb8", font=small)

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
