"""Backtest entry-window parity tests."""
import unittest

from strategy import resolve_first_entry_candle


def outcome(direction, entry, stop, take, candle):
    if direction == "LONG":
        if candle["l"] <= stop:
            return ("LOSS", -1.0, stop)
        if candle["h"] >= take:
            return ("WIN", 2.0, take)
    else:
        if candle["h"] >= stop:
            return ("LOSS", -1.0, stop)
        if candle["l"] <= take:
            return ("WIN", 2.0, take)
    return None


class BacktestEntryWindowTests(unittest.TestCase):
    def test_later_candle_cannot_rescue_expired_setup(self):
        candles = [
            {"h": 100.8, "l": 99.2},  # first 15m: neither level reached
            {"h": 102.2, "l": 99.5},  # later candle reaches target
        ]
        self.assertIsNone(
            resolve_first_entry_candle(outcome, "LONG", 100.0, 99.0, 102.0, candles)
        )

    def test_first_candle_stop_and_target_uses_conservative_stop_rule(self):
        candle = {"h": 102.2, "l": 98.8}
        self.assertEqual(
            resolve_first_entry_candle(outcome, "LONG", 100.0, 99.0, 102.0, [candle]),
            ("LOSS", -1.0, 99.0),
        )

    def test_empty_entry_window_is_not_a_trade(self):
        self.assertIsNone(
            resolve_first_entry_candle(outcome, "LONG", 100.0, 99.0, 102.0, [])
        )


if __name__ == "__main__":
    unittest.main()
