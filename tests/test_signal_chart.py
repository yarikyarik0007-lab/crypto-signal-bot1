import pytest

from signal_chart import render_signal_chart


def candles(count=30):
    rows = []
    for index in range(count):
        close = 100 + index * 0.1
        rows.append({
            "t": index * 900_000,
            "o": close - 0.2,
            "h": close + 0.4,
            "l": close - 0.5,
            "c": close,
            "v": 100 + index,
        })
    return rows


def test_render_signal_chart_returns_png_bytes():
    result = render_signal_chart(candles(), "BTC", "LONG", 103, 102)
    assert result[:8] == bytes((137, 80, 78, 71, 13, 10, 26, 10))
    assert len(result) > 1000


def test_render_signal_chart_rejects_insufficient_candles():
    with pytest.raises(ValueError):
        render_signal_chart(candles(5), "BTC", "LONG", 103, 102)


def test_render_signal_chart_rejects_wrong_stop_side():
    with pytest.raises(ValueError):
        render_signal_chart(candles(), "BTC", "LONG", 103, 104)
