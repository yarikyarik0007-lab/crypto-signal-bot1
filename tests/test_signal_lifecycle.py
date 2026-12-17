from signal_lifecycle import candle_gapped_through_entry, candle_touched_trigger, candle_triggers_entry, quote_is_waiting_for_trigger


def test_long_quote_waits_below_entry():
    assert quote_is_waiting_for_trigger("LONG", 100, 99.8) == (True, "WAITING_FOR_TRIGGER")


def test_long_quote_cancels_after_trigger_crossed():
    assert quote_is_waiting_for_trigger("LONG", 100, 100.01) == (False, "TRIGGER_ALREADY_CROSSED")


def test_short_quote_waits_above_entry():
    assert quote_is_waiting_for_trigger("SHORT", 100, 100.2) == (True, "WAITING_FOR_TRIGGER")


def test_quote_too_far_from_entry_is_rejected():
    assert quote_is_waiting_for_trigger("LONG", 100, 99.0) == (False, "PRICE_MOVED_TOO_FAR")


def test_long_trigger_requires_open_below_entry_and_high_touch():
    assert candle_triggers_entry("LONG", 100, {"o":99,"h":101,"l":98})
    assert not candle_triggers_entry("LONG", 100, {"o":101,"h":102,"l":99})


def test_short_trigger_requires_open_above_entry_and_low_touch():
    assert candle_triggers_entry("SHORT", 100, {"o":101,"h":102,"l":99})
    assert not candle_triggers_entry("SHORT", 100, {"o":99,"h":101,"l":98})

def test_invalid_quote_and_direction_fail_closed():
    assert quote_is_waiting_for_trigger("SIDEWAYS", 100, 99)[0] is False
    assert quote_is_waiting_for_trigger("LONG", 100, float("nan"))[0] is False


def test_malformed_candle_does_not_trigger():
    assert not candle_triggers_entry("LONG", 100, {"o": 99, "h": 98, "l": 97})


def test_recent_candle_touch_detects_cross_then_retrace():
    assert candle_touched_trigger("LONG", 100, {"h": 101, "l": 98})
    assert candle_touched_trigger("SHORT", 100, {"h": 102, "l": 99})
    assert not candle_touched_trigger("LONG", 100, {"h": 99.9, "l": 98})


def test_gap_through_entry_is_cancelled_instead_of_chased():
    assert candle_gapped_through_entry("LONG", 100, {"o": 101, "h": 102, "l": 99})
    assert candle_gapped_through_entry("SHORT", 100, {"o": 99, "h": 101, "l": 98})
    assert not candle_gapped_through_entry("LONG", 100, {"o": 99, "h": 101, "l": 98})
