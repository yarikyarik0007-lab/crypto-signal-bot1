import unittest

from research_v11 import run_variant, simulate_trade, split_indices


def candle(t, o, h, l, c):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": 100.0}


class ExecutionSimulationTests(unittest.TestCase):
    def test_same_candle_stop_and_target_uses_stop(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(900_000, 100, 111, 94, 100),
        ]
        signal = {"direction": "LONG", "sl_price": 95, "tp_price": 110}
        trade = simulate_trade(candles, 0, signal)
        self.assertIsNotNone(trade)
        self.assertEqual(trade["exit_reason"], "STOP_LOSS_SAME_CANDLE")
        self.assertLess(trade["r"], 0)

    def test_gap_through_stop_fills_at_worse_open(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(900_000, 100, 101, 99, 100),
            candle(1_800_000, 90, 92, 88, 91),
        ]
        signal = {"direction": "LONG", "sl_price": 95, "tp_price": 110}
        trade = simulate_trade(candles, 0, signal)
        self.assertIsNotNone(trade)
        self.assertEqual(trade["exit_reason"], "STOP_GAP")
        self.assertLess(trade["exit_price"], 90)

    def test_short_gap_through_stop_fills_at_worse_open(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(900_000, 100, 101, 99, 100),
            candle(1_800_000, 110, 112, 108, 111),
        ]
        signal = {"direction": "SHORT", "sl_price": 105, "tp_price": 90}
        trade = simulate_trade(candles, 0, signal)
        self.assertIsNotNone(trade)
        self.assertEqual(trade["exit_reason"], "STOP_GAP")
        self.assertGreater(trade["exit_price"], 110)

    def test_time_exit_marks_to_market(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(900_000, 100, 103, 99, 102),
            candle(1_800_000, 102, 104, 101, 103),
        ]
        signal = {"direction": "LONG", "sl_price": 95, "tp_price": 110}
        trade = simulate_trade(candles, 0, signal)
        self.assertEqual(trade["exit_reason"], "TIME_EXIT")
        self.assertGreater(trade["r"], 0)


class WalkForwardTests(unittest.TestCase):
    def test_split_is_chronological_70_30(self):
        split, end = split_indices(5000)
        self.assertEqual(split, 3500)
        self.assertEqual(end, 5000)

    def test_evaluator_receives_only_prefix_through_signal_candle(self):
        candles = [candle(i * 900_000, 100, 101, 99, 100) for i in range(500)]
        seen_last_times = []

        def evaluator(prefix, **kwargs):
            seen_last_times.append(prefix[-1]["t"])
            self.assertLessEqual(len(prefix), 400)
            return None

        run_variant(candles, evaluator, {}, start_index=400, end_index=500)
        self.assertTrue(seen_last_times)
        self.assertEqual(seen_last_times[0], candles[400]["t"])
        self.assertEqual(seen_last_times[-1], candles[498]["t"])
        self.assertTrue(all(t <= candles[498]["t"] for t in seen_last_times))


if __name__ == "__main__":
    unittest.main()
