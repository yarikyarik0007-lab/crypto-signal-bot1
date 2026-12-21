"""TradingView chart links for BingX markets."""
from __future__ import annotations

import re
from urllib.parse import quote


def tradingview_chart_url(coin: str, market: str = "perpetual") -> str:
    """Return a TradingView chart URL for a BingX spot or perpetual pair."""
    base = str(coin).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{2,12}", base):
        raise ValueError("coin must be a simple ticker such as BTC or ETH")
    suffix = ".P" if market == "perpetual" else "" if market == "spot" else None
    if suffix is None:
        raise ValueError("market must be 'perpetual' or 'spot'")
    symbol = f"BINGX:{base}USDT{suffix}"
    return f"https://www.tradingview.com/chart/?symbol={quote(symbol, safe='')}"
