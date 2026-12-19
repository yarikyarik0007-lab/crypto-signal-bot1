import unittest
from research_funding_spread_filter import metrics
class TestFundingSpread(unittest.TestCase):
 def test_no_qualifying_periods(self):
  x=[{"spread":.001,"price":.01,"funding":.01} for _ in range(5)]
  m=metrics(x,.0012);self.assertEqual(m["traded_periods"],0);self.assertEqual(m["total_return_pct"],0)
 def test_fixed_hurdle(self):
  x=[{"spread":.003,"price":.001,"funding":.001}]
  m=metrics(x,.0012);self.assertEqual(m["traded_periods"],1);self.assertAlmostEqual(m["total_return_pct"],.08,places=5)
if __name__=="__main__":unittest.main()
