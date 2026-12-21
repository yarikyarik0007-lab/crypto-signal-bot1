from tradingview import tradingview_chart_url


def test_bingx_perpetual_link_opens_on_entry_timeframe():
    assert tradingview_chart_url("btc") == (
        "https://www.tradingview.com/chart/?symbol=BINGX%3ABTCUSDT.P&interval=15"
    )


def test_bingx_spot_link():
    assert tradingview_chart_url("ETH", market="spot") == (
        "https://www.tradingview.com/chart/?symbol=BINGX%3AETHUSDT&interval=15"
    )


def test_custom_timeframe():
    assert tradingview_chart_url("SOL", interval="60").endswith("&interval=60")


def test_rejects_unsafe_ticker():
    try:
        tradingview_chart_url("BTC/USDT")
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe ticker must be rejected")


def test_rejects_unknown_market():
    try:
        tradingview_chart_url("BTC", market="margin")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown market must be rejected")


def test_rejects_unknown_interval():
    try:
        tradingview_chart_url("BTC", interval="10")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown interval must be rejected")
