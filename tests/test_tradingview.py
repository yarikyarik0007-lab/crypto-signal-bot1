from tradingview import tradingview_chart_url


def test_bingx_perpetual_link():
    assert tradingview_chart_url("btc") == (
        "https://www.tradingview.com/chart/?symbol=BINGX%3ABTCUSDT.P"
    )


def test_bingx_spot_link():
    assert tradingview_chart_url("ETH", market="spot") == (
        "https://www.tradingview.com/chart/?symbol=BINGX%3AETHUSDT"
    )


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
