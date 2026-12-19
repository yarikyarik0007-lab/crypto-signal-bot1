"""Render compact Telegram signal charts from closed BingX OHLCV candles.

This is a TradingView-inspired visual, not an official TradingView screenshot
or TradingView market-data feed.
"""
from __future__ import annotations

from io import BytesIO
import math

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 1280, 720
BG = "#0b1220"
PANEL = "#111b2d"
GRID = "#263449"
TEXT = "#d7e0ed"
MUTED = "#8190a5"
UP = "#22c55e"
DOWN = "#ef5350"
ENTRY = "#facc15"
ZONE = "#f59e0b"
FIB = "#60a5fa"


def _number(value: float) -> str:
    return f"{value:.6g}"


def _font():
    return ImageFont.load_default()


def render_signal_chart(
    coin: str,
    direction: str,
    entry: float,
    stop: float,
    take: float,
    chart_data: dict,
) -> bytes:
    """Return a PNG with candles, volume, zone, Fibonacci and trade levels."""
    direction = str(direction).upper()
    if direction not in {"LONG", "SHORT"}:
        raise ValueError("direction must be LONG or SHORT")
    prices = (float(entry), float(stop), float(take))
    if not all(math.isfinite(x) and x > 0 for x in prices):
        raise ValueError("entry, stop and take must be finite positive prices")
    if (direction == "LONG" and not stop < entry < take) or (
        direction == "SHORT" and not take < entry < stop
    ):
        raise ValueError("invalid entry/stop/target ordering")

    candles = chart_data.get("candles") if isinstance(chart_data, dict) else None
    if not isinstance(candles, list) or not 8 <= len(candles) <= 120:
        raise ValueError("chart requires 8 to 120 candles")

    clean = []
    for candle in candles:
        try:
            t = int(candle["t"])
            o, h, low, c = (float(candle[k]) for k in ("o", "h", "l", "c"))
            volume = float(candle.get("v", 0) or 0)
            if (t <= 0 or not all(math.isfinite(x) and x > 0 for x in (o, h, low, c))
                    or not math.isfinite(volume) or volume < 0
                    or low > min(o, c) or h < max(o, c) or low > h):
                continue
            clean.append({"t": t, "o": o, "h": h, "l": low, "c": c, "v": volume})
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if len(clean) < 8:
        raise ValueError("not enough valid candles")
    clean = clean[-120:]

    fibs = []
    for item in chart_data.get("fib_levels", []):
        try:
            ratio, price = float(item["ratio"]), float(item["price"])
            if math.isfinite(ratio) and math.isfinite(price) and price > 0:
                fibs.append((ratio, price))
        except (KeyError, TypeError, ValueError):
            continue

    lines = [
        ("TARGET", prices[2], UP),
        ("ENTRY", prices[0], ENTRY),
        ("STOP", prices[1], DOWN),
    ]
    zone_level = chart_data.get("zone_level")
    try:
        zone_level = float(zone_level)
        if math.isfinite(zone_level) and zone_level > 0:
            lines.append(("ZONE", zone_level, ZONE))
    except (TypeError, ValueError):
        zone_level = None
    for ratio, price in fibs[:2]:
        lines.append((f"FIB {ratio:.3f}", price, FIB))

    all_values = [x for c in clean for x in (c["h"], c["l"])]
    visible = [x for _, x, _ in lines if math.isfinite(x)]
    low_price = min(all_values + visible)
    high_price = max(all_values + visible)
    span = max(high_price - low_price, high_price * 0.002)
    low_price -= span * 0.07
    high_price += span * 0.07

    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)
    font = _font()

    draw.text((42, 24), f"{str(coin).upper()}USDT  |  15m  |  {direction}", fill=TEXT, font=font)
    draw.text((42, 48), "BINGX OHLCV  ·  TRADINGVIEW-INSPIRED CHART", fill=MUTED, font=font)
    draw.text((42, 74), "Closed candles only  |  Zone + Fibonacci + Volume + trade plan", fill=MUTED, font=font)

    left, right = 72, 1085
    top, bottom = 112, 510
    volume_top, volume_bottom = 555, 660
    draw.rounded_rectangle((left, top, right, bottom), radius=8, fill=PANEL)
    draw.rounded_rectangle((left, volume_top, right, volume_bottom), radius=8, fill=PANEL)

    def y_price(value):
        return int(bottom - (value - low_price) / (high_price - low_price) * (bottom - top))

    for i in range(6):
        y = top + i * (bottom - top) // 5
        draw.line((left, y, right, y), fill=GRID, width=1)
        p = high_price - i * (high_price - low_price) / 5
        draw.text((right + 12, y - 6), _number(p), fill=MUTED, font=font)

    count = len(clean)
    step = (right - left) / count
    body_w = max(3, min(9, int(step * 0.58)))
    max_volume = max((c["v"] for c in clean), default=1) or 1

    for i, candle in enumerate(clean):
        x = int(left + (i + 0.5) * step)
        color = UP if candle["c"] >= candle["o"] else DOWN
        y_high, y_low = y_price(candle["h"]), y_price(candle["l"])
        y_open, y_close = y_price(candle["o"]), y_price(candle["c"])
        draw.line((x, y_high, x, y_low), fill=color, width=2)
        draw.rectangle(
            (x - body_w // 2, min(y_open, y_close),
             x + body_w // 2, max(min(y_open, y_close) + 2, max(y_open, y_close))),
            fill=color,
        )
        vol_h = int((candle["v"] / max_volume) * (volume_bottom - volume_top - 8))
        draw.rectangle((x - body_w // 2, volume_bottom - vol_h,
                        x + body_w // 2, volume_bottom - 1), fill=color)

    # Draw price levels and labels in a dedicated right-hand gutter.
    label_y = []
    for label, price, color in lines:
        if not low_price <= price <= high_price:
            continue
        y = y_price(price)
        dash = label.startswith("FIB")
        if dash:
            x = left
            while x < right:
                draw.line((x, y, min(x + 10, right), y), fill=color, width=1)
                x += 16
        else:
            draw.line((left, y, right, y), fill=color, width=2)
        label_y.append((label, price, color, y))

    # Keep labels readable when levels cluster around one price.
    label_y.sort(key=lambda row: row[3])
    last_y = -100
    for label, price, color, y in label_y:
        y_label = max(y, last_y + 15)
        draw.text((right + 12, y_label - 6), f"{label} {_number(price)}", fill=color, font=font)
        last_y = y_label

    draw.text((left + 8, volume_top + 5), "VOLUME", fill=MUTED, font=font)
    draw.text((left, 680), "Chart levels are calculated by the bot from the signal candle history.", fill=MUTED, font=font)

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
