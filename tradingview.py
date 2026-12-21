"""TradingView chart links for the bot's BingX markets."""
from __future__ import annotations

import re
from urllib.parse import quote


def tradingview_chart_url(coin: str, market: str = "perpetual", interval: str = "15") -> str:
    """Open the exact BingX ticker on the bot's 15m entry timeframe by default."""
    base = str(coin).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{2,12}", base):
        raise ValueError("coin must be a simple ticker such as BTC or ETH")
    suffix = ".P" if market == "perpetual" else "" if market == "spot" else None
    if suffix is None:
        raise ValueError("market must be 'perpetual' or 'spot'")
    if interval not in {"1", "3", "5", "15", "30", "45", "60", "120", "180", "240", "D", "W"}:
        raise ValueError("unsupported TradingView interval")
    symbol = f"BINGX:{base}USDT{suffix}"
    return f"https://www.tradingview.com/chart/?symbol={quote(symbol, safe='')}&interval={quote(interval, safe='')}"
