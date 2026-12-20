import math
import unittest

from trade_plan import build_trade_plan, calculate_position_size, entry_is_still_valid


class TradePlanTests(unittest.TestCase):
    def test_long_targets_are_one_two_three_r(self):
        plan = build_trade_plan("LONG", 100, 98)
        self.assertEqual([x["price"] for x in plan["targets"]], [102, 104, 106])
        self.assertEqual(plan["rr_final"], 3)
        self.assertAlmostEqual(sum(x["allocation"] for x in plan["targets"]), 1)

    def test_short_targets_are_one_two_three_r(self):
        plan = build_trade_plan("SHORT", 100, 102)
        self.assertEqual([x["price"] for x in plan["targets"]], [98, 96, 94])

    def test_invalid_stop_side_rejected(self):
        with self.assertRaises(ValueError):
            build_trade_plan("LONG", 100, 101)

    def test_position_size_respects_cash_risk(self):
        result = calculate_position_size(10_000, 0.5, 100, 98)
        self.assertAlmostEqual(result["risk_budget"], 50)
        self.assertAlmostEqual(result["actual_risk"], 50)
        self.assertFalse(result["capped_by_notional"])

    def test_notional_cap_applies(self):
        result = calculate_position_size(10_000, 2, 100, 90, max_notional_pct=50)
        self.assertTrue(result["capped_by_notional"])
        self.assertAlmostEqual(result["notional"], 5_000)

    def test_chase_filter(self):
        self.assertTrue(entry_is_still_valid(100, 100.2))
        self.assertFalse(entry_is_still_valid(100, 101))


if __name__ == "__main__":
    unittest.main()
