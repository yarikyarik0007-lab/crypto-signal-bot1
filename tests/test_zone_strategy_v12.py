import unittest

from zone_strategy_v12 import analyze_setup, resolve_on_minutes, _confirmed_pivots


def candle(o, h, l, c, v=100, t=0):
    return {"o": o, "h": h, "l": l, "c": c, "v": v, "t": t}


class ZoneStrategyTests(unittest.TestCase):
    def test_pivots_are_confirmed_only_after_right_bars(self):
        data = [candle(10, 11, 9, 10) for _ in range(7)]
        data[3] = candle(10, 12, 8, 10)
        pivots = _confirmed_pivots(data, "support", left=2, right=2)
        self.assertEqual(len(pivots), 1)
        self.assertEqual(pivots[0][1], 3)

    def test_stop_wins_when_both_levels_hit_same_minute(self):
        setup = {"direction": "LONG", "entry_price": 100, "sl_price": 98, "tp_price": 104}
        result = resolve_on_minutes(setup, [candle(100, 105, 97, 101)])
        self.assertEqual(result["result"], "LOSS")
        self.assertEqual(result["exit_reason"], "STOP_LOSS")

    def test_long_take_profit_and_fees(self):
        setup = {"direction": "LONG", "entry_price": 100, "sl_price": 98, "tp_price": 104}
        result = resolve_on_minutes(setup, [candle(100, 105, 99, 104)])
        self.assertEqual(result["result"], "WIN")
        self.assertAlmostEqual(result["r"], 1.94, places=2)

    def test_short_stop(self):
        setup = {"direction": "SHORT", "entry_price": 100, "sl_price": 102, "tp_price": 96}
        result = resolve_on_minutes(setup, [candle(100, 103, 95, 98)])
        self.assertEqual(result["result"], "LOSS")

    def test_timeout_does_not_invent_win_or_loss(self):
        setup = {"direction": "LONG", "entry_price": 100, "sl_price": 98, "tp_price": 104}
        result = resolve_on_minutes(setup, [candle(100, 101, 99, 100)])
        self.assertEqual(result["result"], "OPEN")
        self.assertIsNone(result["r"])


if __name__ == "__main__":
    unittest.main()
