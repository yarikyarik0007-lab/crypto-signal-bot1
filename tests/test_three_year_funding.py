import unittest
from research_three_year_funding import funding_adjustment_r, apply_funding_to_trade


class FundingAccountingTests(unittest.TestCase):
    def test_positive_funding_long_pays_short_receives(self):
        events = [{"t": 8, "rate": 0.001, "interval_hours": 8}]
        long_trade = {"direction": "LONG", "entry_time": 1, "exit_time": 9, "entry": 100, "stop": 90, "r": 0}
        short_trade = {"direction": "SHORT", "entry_time": 1, "exit_time": 9, "entry": 100, "stop": 110, "r": 0}
        self.assertAlmostEqual(funding_adjustment_r(long_trade, events, {8: 100}), -0.01)
        self.assertAlmostEqual(funding_adjustment_r(short_trade, events, {8: 100}), 0.01)

    def test_negative_funding_reverses_cashflow(self):
        trade = {"direction": "LONG", "entry_time": 1, "exit_time": 9, "entry": 100, "stop": 90, "r": 0}
        self.assertAlmostEqual(funding_adjustment_r(trade, [{"t": 8, "rate": -0.001}], {8: 100}), 0.01)

    def test_funding_outside_holding_window_is_ignored(self):
        trade = {"direction": "SHORT", "entry_time": 5, "exit_time": 9, "entry": 100, "stop": 110, "r": 0}
        events = [{"t": 4, "rate": 0.01}, {"t": 10, "rate": 0.01}]
        self.assertEqual(funding_adjustment_r(trade, events, {4: 100, 10: 100}), 0.0)

    def test_apply_funding_preserves_gross_and_adds_funding(self):
        trade = {"direction": "LONG", "entry_time": 1, "exit_time": 9, "entry": 100, "stop": 90, "r": -0.2}
        out = apply_funding_to_trade(trade, [{"t": 8, "rate": 0.001}], {8: 100})
        self.assertAlmostEqual(out["funding_r"], -0.01)
        self.assertAlmostEqual(out["r"], -0.21)


if __name__ == "__main__":
    unittest.main()
