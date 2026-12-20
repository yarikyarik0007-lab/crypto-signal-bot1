from trade_journal import calculate_realized_r, parse_positive_price


def test_parse_positive_price_accepts_decimal_comma():
    assert parse_positive_price("67 250,5") == 67250.5


def test_parse_positive_price_rejects_invalid_values():
    assert parse_positive_price("abc") is None
    assert parse_positive_price("-1") is None
    assert parse_positive_price("nan") is None


def test_long_realized_r_uses_original_stop_distance():
    assert calculate_realized_r("LONG", 100, 106, 98) == 3.0


def test_short_realized_r_uses_original_stop_distance():
    assert calculate_realized_r("SHORT", 100, 94, 102) == 3.0


def test_realized_r_returns_none_for_invalid_risk():
    assert calculate_realized_r("LONG", 100, 106, 100) is None
    assert calculate_realized_r("UNKNOWN", 100, 106, 98) is None
