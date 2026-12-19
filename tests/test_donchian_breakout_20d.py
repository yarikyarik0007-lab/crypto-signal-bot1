import unittest
from research_donchian_breakout_20d import summarize
class DonchianTests(unittest.TestCase):
 def test_minimum_active_periods(self):
  self.assertFalse(summarize([{"net_return_pct":.2,"active_assets":1} for _ in range(10)],.0012,"x")["robustness_gate"])
 def test_flat_periods_count_in_drawdown_curve(self):
  rows=[{"net_return_pct":.3,"active_assets":1} for _ in range(20)]+[{"net_return_pct":0,"active_assets":0} for _ in range(10)]
  self.assertEqual(summarize(rows,.0012,"x")["holding_periods"],30)
 def test_negative_sequence_fails(self):
  self.assertFalse(summarize([{"net_return_pct":-.2,"active_assets":1} for _ in range(25)],.0012,"x")["robustness_gate"])
if __name__=="__main__": unittest.main()
