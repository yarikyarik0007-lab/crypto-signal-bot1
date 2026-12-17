from backtest_execution import resolve_exit


def test_long_stop_gap_fills_at_adverse_open():
    assert resolve_exit("LONG", 100, 99, 102, {"o": 98, "h": 100, "l": 97}) == ("LOSS", -2.12, 98.0)


def test_short_stop_gap_fills_at_adverse_open():
    assert resolve_exit("SHORT", 100, 101, 98, {"o": 102, "h": 103, "l": 100}) == ("LOSS", -2.12, 102.0)


def test_long_take_gap_uses_target_without_optimistic_price_improvement():
    assert resolve_exit("LONG", 100, 99, 102, {"o": 103, "h": 104, "l": 102.5}) == ("WIN", 1.88, 102.0)


def test_short_take_gap_uses_target_without_optimistic_price_improvement():
    assert resolve_exit("SHORT", 100, 101, 98, {"o": 97, "h": 99, "l": 96}) == ("WIN", 1.88, 98.0)


def test_intrabar_stop_and_take_same_candle_remains_stop_first():
    assert resolve_exit("LONG", 100, 99, 102, {"o": 100, "h": 103, "l": 98}) == ("LOSS", -1.12, 99.0)


def test_no_exit_when_neither_level_is_touched():
    assert resolve_exit("LONG", 100, 99, 102, {"o": 100, "h": 101, "l": 99.5}) is None


def test_invalid_candle_or_price_order_fails_closed():
    assert resolve_exit("LONG", 100, 102, 99, {"o": 100, "h": 101, "l": 98}) is None
    assert resolve_exit("LONG", 100, 99, 102, {"o": 100, "h": 98, "l": 97}) is None
