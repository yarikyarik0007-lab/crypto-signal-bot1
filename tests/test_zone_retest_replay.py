import unittest

from run_zone_retest_replay import aggregate, resolve_trade, summarize, M1_MS, M15_MS


def minute_rows(start, count, price=100.0):
    return [
        {"t": start + i * M1_MS, "o": price, "h": price + 1,
         "l": price - 1, "c": price, "v": 10.0}
        for i in range(count)
    ]


class ZoneRetestReplayTests(unittest.TestCase):
    def test_aggregate_requires_full_gap_free_bar(self):
        rows = minute_rows(0, 15)
        result = aggregate(rows, M15_MS)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["t"], 0)
        self.assertEqual(result[0]["v"], 150.0)
        self.assertEqual(aggregate(rows[:-1], M15_MS), [])

    def test_aggregate_rejects_internal_gap(self):
        rows = minute_rows(0, 15)
        del rows[7]
        self.assertEqual(aggregate(rows, M15_MS), [])

    def test_m1_same_bar_dual_hit_is_stop_first(self):
        rows = minute_rows(0, 240)
        rows[0].update({"h": 103, "l": 97})
        result = resolve_trade("LONG", 100, 98, 102, rows)
        self.assertEqual(result["result"], "LOSS")
        self.assertTrue(result["dual_hit_m1"])
        self.assertEqual(result["gross_r"], -1.0)

    def test_timeout_is_marked_to_last_m1_close(self):
        rows = minute_rows(0, 240, price=100)
        for row in rows:
            row.update({"h": 101, "l": 99, "c": 100.5})
        result = resolve_trade("LONG", 100, 98, 104, rows, fee_rate=0, slippage_rate=0)
        self.assertEqual(result["result"], "TIMEOUT")
        self.assertAlmostEqual(result["gross_r"], 0.25)
        self.assertEqual(result["bars_held_m1"], 240)

    def test_early_stop_is_resolved_even_near_data_end(self):
        rows = minute_rows(0, 12)
        rows[0].update({"h": 101, "l": 97})
        result = resolve_trade("LONG", 100, 98, 104, rows)
        self.assertEqual(result["result"], "LOSS")

    def test_summary_aggregates_fee_and_slippage_costs(self):
        trade = {"net_r": 1.0, "gross_r": 1.3, "fees_r": 0.2,
                 "slippage_r": 0.1, "dual_hit_m1": False}
        result = summarize([trade])
        self.assertAlmostEqual(result["fees_r"], 0.2)
        self.assertAlmostEqual(result["slippage_r"], 0.1)
        self.assertAlmostEqual(result["net_r"], 1.0)

    def test_insufficient_future_data_without_exit_is_unresolved(self):
        rows = minute_rows(0, 239)
        for row in rows:
            row.update({"h": 101, "l": 99, "c": 100.5})
        self.assertIsNone(resolve_trade("LONG", 100, 98, 104, rows))

    def test_missing_minute_before_exit_is_unresolved(self):
        rows = minute_rows(0, 240)
        rows[1]["t"] += M1_MS
        self.assertIsNone(resolve_trade("LONG", 100, 98, 104, rows))


if __name__ == "__main__":
    unittest.main()
