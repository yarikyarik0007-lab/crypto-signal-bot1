from research_strategy_1h import (
    _find_short_entry,
    _resolve_short_exit,
    aggregate_closed_1h,
    chronological_split,
    evaluate_short_pullback,
    metrics,
)


def _candle(t, o, h, l, c, v=10):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


def test_aggregate_requires_four_aligned_quarters():
    rows = [
        _candle(3_600_000, 100, 102, 99, 101),
        _candle(4_500_000, 101, 103, 100, 102),
        _candle(5_400_000, 102, 104, 101, 103),
        _candle(6_300_000, 103, 105, 102, 104),
        _candle(7_200_000, 104, 106, 103, 105),
    ]
    hourly = aggregate_closed_1h(rows)
    assert len(hourly) == 1
    assert hourly[0] == {
        "t": 3_600_000, "o": 100.0, "h": 105.0, "l": 99.0, "c": 104.0, "v": 40.0
    }


def test_aggregate_rejects_missing_quarter_and_bad_alignment():
    rows = [
        _candle(0, 100, 102, 99, 101),
        _candle(900_000, 101, 103, 100, 102),
        _candle(2_700_000, 103, 105, 102, 104),
        _candle(3_600_000, 104, 106, 103, 105),
    ]
    assert aggregate_closed_1h(rows) == []


def test_short_entry_cancels_when_price_gaps_below_entry():
    rows = [_candle(3_600_000, 99, 100, 98, 99)]
    assert _find_short_entry(rows, 0, 100, 2, 1) is None


def test_short_entry_triggers_on_retest_from_above():
    rows = [_candle(3_600_000, 101, 102, 99, 100)]
    assert _find_short_entry(rows, 0, 100, 2, 1) == 0


def test_entry_candle_stop_is_conservatively_counted_as_loss():
    row = _candle(3_600_000, 101, 103, 99, 100)
    assert _resolve_short_exit(row, 100, 102, 94, 2, entry_bar=True) == (
        "LOSS", -1.0, 102
    )


def test_entry_candle_take_only_touch_is_not_counted_as_win():
    row = _candle(3_600_000, 101, 101.5, 93, 99)
    assert _resolve_short_exit(row, 100, 102, 94, 2, entry_bar=True) is None


def test_stop_first_when_stop_and_take_hit_in_same_candle():
    row = _candle(7_200_000, 100, 103, 93, 96)
    assert _resolve_short_exit(row, 100, 102, 94, 2) == (
        "LOSS", -1.0, 102
    )


def test_short_stop_gap_fills_at_adverse_open():
    row = _candle(7_200_000, 104, 105, 101, 103)
    assert _resolve_short_exit(row, 100, 102, 94, 2) == (
        "LOSS", -2.0, 104
    )


def test_short_take_gap_fills_at_target_without_improvement():
    row = _candle(7_200_000, 92, 93, 90, 91)
    assert _resolve_short_exit(row, 100, 102, 94, 2) == (
        "WIN", 3.0, 94
    )


def test_chronological_split_is_60_20_20():
    train_end, validation_end = chronological_split([{}] * 100)
    assert (train_end, validation_end) == (60, 80)


def test_metrics_report_net_r_and_frequency():
    rows = [
        {"entry_time": 1, "coin": "BTC", "r": 2.0},
        {"entry_time": 2, "coin": "ETH", "r": -1.0},
        {"entry_time": 3, "coin": "BTC", "r": 1.0},
    ]
    result = metrics(rows, 2.0)
    assert result["trades"] == 3
    assert result["profit_factor"] == 3.0
    assert result["total_r_non_portfolio"] == 2.0
    assert result["signals_per_day"] == 1.5
