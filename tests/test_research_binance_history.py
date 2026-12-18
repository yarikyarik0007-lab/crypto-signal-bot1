from research_binance_history import M15_MS, parse_kline


def _row(stamp=900_000):
    return [
        stamp, "100", "105", "95", "102", "12.5",
        stamp + M15_MS - 1, "1234", 50, "6", "612", "0",
    ]


def test_parse_binance_kline_to_canonical_ohlcv():
    parsed = parse_kline(_row(), start_ms=900_000, now_ms=2_000_000)
    assert parsed == {
        "t": 900_000, "o": 100.0, "h": 105.0, "l": 95.0,
        "c": 102.0, "v": 12.5,
    }


def test_parse_rejects_unclosed_candle():
    assert parse_kline(_row(1_800_000), start_ms=900_000, now_ms=2_000_000) is None


def test_parse_rejects_candle_before_requested_window():
    assert parse_kline(_row(900_000), start_ms=1_000_000, now_ms=2_000_000) is None


def test_parse_rejects_invalid_ohlc_geometry():
    row = _row()
    row[2] = "99"
    assert parse_kline(row, start_ms=900_000, now_ms=2_000_000) is None


def test_parse_rejects_nan_and_negative_volume():
    row = _row()
    row[5] = "nan"
    assert parse_kline(row, start_ms=900_000, now_ms=2_000_000) is None
    row = _row()
    row[5] = "-1"
    assert parse_kline(row, start_ms=900_000, now_ms=2_000_000) is None
