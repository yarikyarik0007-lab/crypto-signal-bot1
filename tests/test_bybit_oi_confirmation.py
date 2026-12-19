import unittest

from research_bybit_oi_confirmation import (
    align_bybit_oi, convert_to_notional, event_confirmation, parse_bybit_rows,
)
from research_derivatives_event_study import M15_MS

class BybitOiConfirmationTests(unittest.TestCase):
    def test_parser_filters_bad_and_out_of_range_rows(self):
        rows = [
            {"timestamp": "1000", "openInterest": "2"},
            {"timestamp": "2000", "openInterest": "0"},
            {"timestamp": "3000", "openInterest": "bad"},
            {"timestamp": "4000", "openInterest": "3"},
        ]
        parsed = parse_bybit_rows(rows, 1000, 3000)
        self.assertEqual(parsed, [{"t": 1000, "oi": 2.0}])

    def test_notional_uses_last_completed_close_at_or_before_observation(self):
        candles = [
            {"t": 0, "c": 100},
            {"t": M15_MS, "c": 110},
        ]
        converted = convert_to_notional(candles, [{"t": M15_MS + 1, "oi": 2}])
        self.assertEqual(converted[0]["oi_value"], 200)

    def test_alignment_does_not_use_future_or_stale_oi(self):
        candles = [{"t": 0, "o": 10, "h": 11, "l": 9, "c": 10, "v": 1}]
        future = align_bybit_oi(candles, [{"t": M15_MS + 1, "oi": 1, "oi_value": 10}])
        stale_candles = [{"t": 2 * M15_MS, "o": 10, "h": 11, "l": 9, "c": 10, "v": 1}]
        stale = align_bybit_oi(stale_candles, [{"t": 0, "oi": 1, "oi_value": 10}])
        self.assertEqual(future, [])
        self.assertEqual(stale, [])

    def test_alignment_uses_recent_observation(self):
        candles = [{"t": 0, "o": 10, "h": 11, "l": 9, "c": 10, "v": 1}]
        aligned = align_bybit_oi(candles, [{"t": 600_000, "oi": 2, "oi_value": 20}])
        self.assertEqual(len(aligned), 1)
        self.assertEqual(aligned[0]["oi_age_ms"], 300_000)

    def test_confirmation_requires_same_oi_impulse(self):
        event = {"time": 4 * M15_MS, "event": "oi_flush_reclaim"}
        by_time = {
            0: {"oi_value": 1000},
            4 * M15_MS: {"oi_value": 980},
        }
        confirmed, change = event_confirmation(event, by_time)
        self.assertTrue(confirmed)
        self.assertAlmostEqual(change, -0.02)

    def test_missing_reference_window_is_not_confirmed(self):
        event = {"time": 4 * M15_MS, "event": "oi_flush_reclaim"}
        self.assertEqual(event_confirmation(event, {}), (None, None))


if __name__ == "__main__":
    unittest.main()
