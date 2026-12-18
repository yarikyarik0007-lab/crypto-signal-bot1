import unittest
from research_cross_sectional import _zscore_map, _features_at, _portfolio_period, _metrics

class CrossSectionalTests(unittest.TestCase):
 def test_zscore_constant_values_are_zero(self):
  self.assertEqual(_zscore_map({"A":1,"B":1}),{"A":0.0,"B":0.0})
 def test_zscore_centered(self):
  z=_zscore_map({"A":1,"B":2,"C":3})
  self.assertAlmostEqual(sum(z.values()),0.0,places=10)
 def test_feature_requires_complete_history(self):
  self.assertIsNone(_features_at({"A":{0:{"c":1,"v":1}}},"A",0))
 def test_equal_weight_long_short_is_gross_one(self):
  row={"signal_time":1,"momentum":{str(i):float(i) for i in range(8)},
   "volume":{str(i):0.0 for i in range(8)},"forward":{str(i):0.0 for i in range(8)},"btc_forward":0.0}
  out=_portfolio_period([row],0.0,0.0012)[0]
  self.assertAlmostEqual(out["gross"],0.0)
  self.assertEqual(len(out["longs"]),2);self.assertEqual(len(out["shorts"]),2)
 def test_metrics_flat_equity(self):
  m=_metrics([{"net":0.0,"gross":0.0} for _ in range(3)])
  self.assertEqual(m["total_return_pct"],0.0)
  self.assertEqual(m["max_drawdown_pct"],0.0)
if __name__=="__main__":unittest.main()
