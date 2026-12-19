import unittest
from research_funding_carry_cross_sectional import stats
class FundingCarryTests(unittest.TestCase):
 def test_stats(self):
  s=stats([{"net":.01,"price_pnl":0.,"funding_pnl":.01},{"net":-.005,"price_pnl":-.01,"funding_pnl":.005}]); self.assertEqual(s["periods"],2); self.assertGreater(s["profit_factor"],1)
 def test_empty(self): self.assertEqual(stats([]),{"periods":0})
if __name__=="__main__": unittest.main()
