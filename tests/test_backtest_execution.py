from backtest_execution import find_entry_trigger, resolve_exit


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


def test_entry_candle_take_only_is_not_counted_as_a_win_long():
    assert resolve_exit("LONG", 100, 99, 102, {"o": 99.5, "h": 103, "l": 99.2}, entry_candle=True) is None


def test_entry_candle_take_only_is_not_counted_as_a_win_short():
    assert resolve_exit("SHORT", 100, 101, 98, {"o": 100.5, "h": 100.8, "l": 97}, entry_candle=True) is None


def test_entry_candle_stop_and_take_is_conservatively_a_loss():
    assert resolve_exit("LONG", 100, 99, 102, {"o": 99.5, "h": 103, "l": 98}, entry_candle=True) == ("LOSS", -1.12, 99.0)


def test_long_entry_waits_for_trigger_on_second_candle():
    candles = [
        {"o": 99.7, "h": 99.8, "l": 99.5, "c": 99.75},
        {"o": 99.8, "h": 100.2, "l": 99.7, "c": 100.1},
    ]
    assert find_entry_trigger("LONG", 100, candles, 0) == 1


def test_short_entry_waits_for_trigger_on_second_candle():
    candles = [
        {"o": 100.3, "h": 100.5, "l": 100.2, "c": 100.25},
        {"o": 100.2, "h": 100.4, "l": 99.8, "c": 99.9},
    ]
    assert find_entry_trigger("SHORT", 100, candles, 0) == 1


def test_entry_is_cancelled_when_first_candle_gaps_through():
    candles = [{"o": 101, "h": 102, "l": 99}]
    assert find_entry_trigger("LONG", 100, candles, 0) is None


def test_entry_expires_after_two_candles_without_trigger():
    candles = [
        {"o": 99.8, "h": 99.9, "l": 99.7, "c": 99.9},
        {"o": 99.8, "h": 99.95, "l": 99.7, "c": 99.95},
        {"o": 99.9, "h": 100.2, "l": 99.8, "c": 100.1},
    ]
    assert find_entry_trigger("LONG", 100, candles, 0, max_wait_candles=2) is None


def test_long_entry_is_cancelled_if_open_quote_is_too_far():
    candles = [{"o": 99.0, "h": 99.5, "l": 98.8, "c": 99.2}]
    assert find_entry_trigger("LONG", 100, candles, 0, stop=99) is None


def test_short_entry_is_cancelled_if_open_quote_is_too_far():
    candles = [{"o": 101.0, "h": 101.2, "l": 100.5, "c": 100.8}]
    assert find_entry_trigger("SHORT", 100, candles, 0, stop=101) is None


def test_entry_is_cancelled_if_close_quote_moves_too_far():
    candles = [
        {"o": 99.8, "h": 99.9, "l": 99.0, "c": 99.1},
        {"o": 99.1, "h": 99.7, "l": 98.9, "c": 99.0},
    ]
    assert find_entry_trigger("LONG", 100, candles, 0, stop=99) is None


from research_backtest import candidate_passes_gate


def _candidate_metrics(*, trades, total_r, profit_factor, trades_per_day):
    return {
        "trades": trades,
        "total_r": total_r,
        "profit_factor": profit_factor,
        "trades_per_day": trades_per_day,
    }


def test_candidate_gate_accepts_consistent_profitable_low_frequency_setup():
    train = _candidate_metrics(trades=100, total_r=12, profit_factor=1.2, trades_per_day=2.5)
    validation = _candidate_metrics(trades=45, total_r=4, profit_factor=1.1, trades_per_day=2.2)
    assert candidate_passes_gate(train, validation)


def test_candidate_gate_rejects_high_signal_frequency():
    train = _candidate_metrics(trades=100, total_r=12, profit_factor=1.2, trades_per_day=2.5)
    validation = _candidate_metrics(trades=160, total_r=20, profit_factor=1.3, trades_per_day=8.0)
    assert not candidate_passes_gate(train, validation)


def test_candidate_gate_rejects_negative_holdout_like_validation_performance():
    train = _candidate_metrics(trades=100, total_r=12, profit_factor=1.2, trades_per_day=2.5)
    validation = _candidate_metrics(trades=45, total_r=-2, profit_factor=0.9, trades_per_day=2.2)
    assert not candidate_passes_gate(train, validation)


def test_candidate_gate_rejects_too_small_sample():
    train = _candidate_metrics(trades=40, total_r=12, profit_factor=1.2, trades_per_day=2.5)
    validation = _candidate_metrics(trades=20, total_r=4, profit_factor=1.1, trades_per_day=2.2)
    assert not candidate_passes_gate(train, validation)
