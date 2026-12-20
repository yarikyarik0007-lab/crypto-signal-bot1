"""TradingView-style PNG snapshots rendered from exchange OHLCV candles (not TradingView screenshots)."""
from __future__ import annotations

from io import BytesIO
import math


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    out = []
    value = float(values[0])
    for item in values:
        value = alpha * float(item) + (1.0 - alpha) * value
        out.append(value)
    return out


def render_signal_chart(candles, plan, coin="BTC/USDT", timeframe="15m", indicators=None):
    """Return a PNG bytes object with candles, EMA overlays, volume and trade levels."""
    if len(candles) < 20:
        raise ValueError("at least 20 candles are required")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    closes = [float(c["c"]) for c in candles]
    if any(not math.isfinite(x) or x <= 0 for x in closes):
        raise ValueError("candle closes must be finite and positive")
    x = list(range(len(candles)))
    fig, (ax, volume_ax) = plt.subplots(
        2, 1, figsize=(12, 7), sharex=True,
        gridspec_kw={"height_ratios": [4, 1]}, facecolor="#101722"
    )
    for axis in (ax, volume_ax):
        axis.set_facecolor("#101722")
        axis.tick_params(colors="#b9c5d3", labelsize=8)
        for spine in axis.spines.values():
            spine.set_color("#344254")
        axis.grid(True, color="#263445", linewidth=0.55, alpha=0.75)

    for i, candle in enumerate(candles):
        o, h, low, close = (float(candle[k]) for k in ("o", "h", "l", "c"))
        up = close >= o
        color = "#19c784" if up else "#ea5965"
        ax.vlines(i, low, h, color=color, linewidth=1)
        body_low, body_high = min(o, close), max(o, close)
        height = max(body_high - body_low, max(abs(close), 1) * 0.00005)
        ax.add_patch(Rectangle((i - 0.32, body_low), 0.64, height,
                               facecolor=color, edgecolor=color, linewidth=0.7))
        volume_ax.bar(i, float(candle.get("v", 0)), color=color, width=0.64, alpha=0.8)

    ax.plot(x, _ema(closes, 20), color="#f4c95d", linewidth=1.15, label="EMA 20")
    ax.plot(x, _ema(closes, 50), color="#65a9ff", linewidth=1.15, label="EMA 50")
    ax.axhline(float(plan["entry"]), color="#e8edf4", linestyle="--", linewidth=1.0, label="Entry")
    ax.axhline(float(plan["stop"]), color="#ea5965", linestyle="--", linewidth=1.1, label="Stop")
    for target in plan["targets"]:
        ax.axhline(float(target["price"]), color="#19c784", linestyle=":", linewidth=0.95,
                   label=f'{target["name"]} ({target["r_multiple"]:g}R)')
    ax.set_title(f'{coin}  |  {timeframe}  |  {plan["direction"]}', color="#f2f5f8",
                 fontsize=13, loc="left", pad=12)
    ax.legend(loc="upper left", ncol=3, fontsize=7, facecolor="#182434",
              edgecolor="#344254", labelcolor="#e8edf4")
    volume_ax.set_ylabel("Volume", color="#b9c5d3", fontsize=8)
    volume_ax.set_xlabel("Closed candles →", color="#b9c5d3", fontsize=8)
    if indicators:
        labels = [f"{key}: {value}" for key, value in indicators.items()]
        fig.text(0.99, 0.015, "   |   ".join(labels), ha="right", color="#b9c5d3", fontsize=7)
    fig.text(0.01, 0.015, "Crypto Signals · exchange OHLCV", color="#718096", fontsize=7)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    output = BytesIO()
    fig.savefig(output, format="png", dpi=150, facecolor=fig.get_facecolor(), bbox_inches="tight")
    plt.close(fig)
    return output.getvalue()
