"""Render a compact TradingView-style signal chart from the exact BingX OHLC snapshot.

This is not a screenshot of TradingView. It is a deterministic PNG generated from
the closed candles used by the strategy, with the signal's planned levels marked.
"""
from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from math import isfinite

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 1200, 760
BG = (14, 18, 25)
PANEL = (20, 26, 35)
GRID = (42, 51, 64)
TEXT = (220, 228, 238)
MUTED = (135, 148, 166)
UP = (38, 190, 130)
DOWN = (235, 84, 94)
ENTRY = (245, 190, 75)
TP = (38, 190, 130)
SL = (235, 84, 94)


def _font(size: int, bold: bool = False):
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"]
        if bold else
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def _ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1)
    result = [values[0]]
    for value in values[1:]:
        result.append(result[-1] + alpha * (value - result[-1]))
    return result


def _price(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{value:.8f}".rstrip("0").rstrip(".")


def render_signal_chart(
    candles: list[dict],
    *,
    coin: str,
    direction: str,
    entry: float,
    stop_loss: float,
    take_profit: float,
    signal_time_ms: int | None = None,
) -> bytes:
    """Return a PNG chart. Raises ValueError for invalid/inadequate input."""
    if len(candles) < 20:
        raise ValueError("at least 20 candles are required")
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")
    levels = (float(entry), float(stop_loss), float(take_profit))
    if not all(isfinite(x) and x > 0 for x in levels):
        raise ValueError("entry/SL/TP must be finite positive numbers")
    if direction == "LONG" and not (take_profit > entry > stop_loss):
        raise ValueError("invalid LONG levels")
    if direction == "SHORT" and not (stop_loss > entry > take_profit):
        raise ValueError("invalid SHORT levels")

    clean = []
    for candle in candles[-80:]:
        try:
            row = {key: float(candle[key]) for key in ("o", "h", "l", "c")}
            row["t"] = int(candle["t"])
            row["v"] = max(0.0, float(candle.get("v", 0) or 0))
            if (not all(isfinite(row[k]) for k in ("o", "h", "l", "c", "v"))
                    or min(row["o"], row["h"], row["l"], row["c"]) <= 0
                    or row["l"] > min(row["o"], row["c"])
                    or row["h"] < max(row["o"], row["c"])
                    or row["l"] > row["h"]):
                continue
            clean.append(row)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if len(clean) < 20:
        raise ValueError("not enough valid candles")

    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)
    title_font = _font(30, True)
    label_font = _font(19, True)
    body_font = _font(17)
    small_font = _font(14)

    draw.rectangle((0, 0, WIDTH, 82), fill=PANEL)
    draw.text((34, 20), f"{coin.upper()}/USDT  ·  15m", font=title_font, fill=TEXT)
    side_color = UP if direction == "LONG" else DOWN
    draw.rounded_rectangle((900, 20, 1160, 62), radius=12, fill=side_color)
    draw.text((928, 27), "ЛОНГ" if direction == "LONG" else "ШОРТ", font=label_font, fill=(255, 255, 255))

    left, right = 54, 1085
    top, bottom = 118, 610
    volume_top, volume_bottom = 632, 700
    highs = [c["h"] for c in clean]
    lows = [c["l"] for c in clean]
    lo = min(lows + [stop_loss, entry, take_profit])
    hi = max(highs + [stop_loss, entry, take_profit])
    pad = max((hi - lo) * 0.10, hi * 0.001)
    lo, hi = lo - pad, hi + pad
    if hi <= lo:
        raise ValueError("invalid chart price range")

    def y_of(price: float) -> float:
        return bottom - (price - lo) / (hi - lo) * (bottom - top)

    for i in range(6):
        y = top + (bottom - top) * i / 5
        draw.line((left, y, right, y), fill=GRID, width=1)
        p = hi - (hi - lo) * i / 5
        draw.text((right + 12, y - 10), _price(p), font=small_font, fill=MUTED)
    for i in range(9):
        x = left + (right - left) * i / 8
        draw.line((x, top, x, volume_bottom), fill=(31, 39, 51), width=1)

    n = len(clean)
    step = (right - left) / n
    body_w = max(4, min(10, step * 0.62))
    closes = [c["c"] for c in clean]
    ema20, ema50 = _ema(closes, 20), _ema(closes, 50)

    max_volume = max((c["v"] for c in clean), default=0.0) or 1.0
    for i, candle in enumerate(clean):
        x = left + (i + 0.5) * step
        rising = candle["c"] >= candle["o"]
        color = UP if rising else DOWN
        y_hi, y_lo = y_of(candle["h"]), y_of(candle["l"])
        y_o, y_c = y_of(candle["o"]), y_of(candle["c"])
        draw.line((x, y_hi, x, y_lo), fill=color, width=2)
        draw.rectangle((x - body_w / 2, min(y_o, y_c),
                        x + body_w / 2, max(y_o, y_c) if abs(y_o-y_c) > 1 else min(y_o,y_c)+2),
                       fill=color)
        vh = (candle["v"] / max_volume) * (volume_bottom - volume_top)
        draw.rectangle((x - body_w / 2, volume_bottom - vh,
                        x + body_w / 2, volume_bottom),
                       fill=(55, 105, 94) if rising else (120, 66, 75))

    for series, color in ((ema20, (75, 156, 235)), (ema50, (183, 132, 235))):
        points = []
        for i, value in enumerate(series):
            x = left + (i + 0.5) * step
            points.append((x, y_of(value)))
        if len(points) > 1:
            draw.line(points, fill=color, width=3)

    def level_line(price: float, color, label: str, dash: bool = False):
        y = y_of(price)
        if dash:
            x = left
            while x < right:
                draw.line((x, y, min(x + 13, right), y), fill=color, width=2)
                x += 22
        else:
            draw.line((left, y, right, y), fill=color, width=2)
        tag = f"{label}  {_price(price)}"
        box = draw.textbbox((0, 0), tag, font=small_font)
        tw = box[2] - box[0]
        draw.rounded_rectangle((left + 8, y - 23, left + 24 + tw, y - 2),
                               radius=5, fill=color)
        draw.text((left + 16, y - 22), tag, font=small_font, fill=(12, 16, 22))

    level_line(take_profit, TP, "ТЕЙК")
    level_line(entry, ENTRY, "ВХОД", dash=True)
    level_line(stop_loss, SL, "СТОП")

    legend_y = 724
    draw.line((60, legend_y, 95, legend_y), fill=(75, 156, 235), width=3)
    draw.text((103, legend_y - 10), "EMA 20", font=small_font, fill=MUTED)
    draw.line((205, legend_y, 240, legend_y), fill=(183, 132, 235), width=3)
    draw.text((248, legend_y - 10), "EMA 50", font=small_font, fill=MUTED)
    draw.text((430, legend_y - 10), "BingX OHLC · закрытые свечи · не скриншот TradingView",
              font=small_font, fill=MUTED)

    stamp = signal_time_ms or clean[-1]["t"]
    try:
        dt = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc)
        stamp_text = dt.strftime("%d.%m.%Y %H:%M UTC")
    except (ValueError, OverflowError, OSError):
        stamp_text = "время сигнала недоступно"
    draw.text((left, 91), f"Свеча сигнала: {stamp_text}", font=small_font, fill=MUTED)

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
