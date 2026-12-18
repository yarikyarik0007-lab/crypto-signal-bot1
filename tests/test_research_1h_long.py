from research_strategy_1h_long import (
    CANDIDATE, _find_long_entry, _resolve_long_exit, evaluate_long_pullback,
)


def test_long_entry_does_not_chase_gap_up():
    candles = [{"o": 102, "h": 104, "l": 101, "c": 103}]
    assert _find_long_entry(candles, 0, 100, 2, 1) is None


def test_long_entry_accepts_pullback_to_planned_price():
    candles = [{"o": 99, "h": 101, "l": 98, "c": 100}]
    assert _find_long_entry(candles, 0, 100, 2, 1) == 0


def test_long_exit_resolves_same_bar_stop_before_take():
    row = {"o": 100, "h": 113, "l": 96}
    assert _resolve_long_exit(row, 97, 109, 3) == ("LOSS", -1.0, 97)


def test_long_exit_models_adverse_gap_through_stop():
    row = {"o": 94, "h": 98, "l": 92}
    status, gross_r, exit_price = _resolve_long_exit(row, 97, 109, 3)
    assert status == "LOSS"
    assert gross_r < -1.0
    assert exit_price == 94


def test_long_setup_requires_bullish_regime_and_pullback():
    index = 400
    candles = [{"o": 100, "h": 102, "l": 98, "c": 101}] * (index + 1)
    indicators = {
        "ema20": [None] * index + [100.5],
        "ema50": [None] * index + [105.0],
        "ema200": [None] * index + [99.0],
        "rsi": [None] * index + [55.0],
        "atr": [None] * index + [2.0],
        "adx": [None] * index + [22.0],
    }
    signal = evaluate_long_pullback(candles, indicators, index)
    assert signal is not None
    assert signal["direction"] == "LONG"
    assert signal["stop"] < signal["entry"] < signal["take"]


def test_long_setup_rejects_bearish_regime():
    index = 400
    candles = [{"o": 100, "h": 102, "l": 98, "c": 101}] * (index + 1)
    indicators = {
        "ema20": [None] * index + [100.5],
        "ema50": [None] * index + [98.0],
        "ema200": [None] * index + [99.0],
        "rsi": [None] * index + [55.0],
        "atr": [None] * index + [2.0],
        "adx": [None] * index + [22.0],
    }
    assert evaluate_long_pullback(candles, indicators, index) is None
