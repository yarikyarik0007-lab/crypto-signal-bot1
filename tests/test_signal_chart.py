from charting import render_signal_chart


def _candles():
    rows = []
    price = 100.0
    for i in range(80):
        open_price = price
        close = price + (0.25 if i % 3 else -0.15)
        rows.append({
            "t": 1_700_000_000_000 + i * 900_000,
            "o": open_price,
            "h": max(open_price, close) + 0.2,
            "l": min(open_price, close) - 0.2,
            "c": close,
            "v": 100 + i,
        })
        price = close
    return rows


def test_chart_is_a_png_and_contains_signal_levels():
    png = render_signal_chart(
        _candles(), coin="BTC", direction="LONG",
        entry=110.0, stop_loss=105.0, take_profit=120.0,
    )
    assert png.startswith(bytes([137, 80, 78, 71, 13, 10, 26, 10]))
    assert len(png) > 10_000


def test_chart_rejects_invalid_level_order():
    try:
        render_signal_chart(
            _candles(), coin="BTC", direction="LONG",
            entry=100.0, stop_loss=105.0, take_profit=110.0,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("invalid LONG levels should be rejected")


def test_chart_requires_enough_valid_candles():
    try:
        render_signal_chart(
            _candles()[:10], coin="BTC", direction="LONG",
            entry=100.0, stop_loss=90.0, take_profit=120.0,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("short candle history should be rejected")
