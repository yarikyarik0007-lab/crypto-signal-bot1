import unittest
from research_daily_cross_sectional_momentum import aggregate_daily, funding_return, short_price_return, summarize

class DailyMomentumTests(unittest.TestCase):
    def test_requires_complete_24_hour_day_of_96_m15_bars(self):
        rows=[{"t":i*900000,"o":100+i,"h":102+i,"l":99+i,"c":101+i} for i in range(96)]
        self.assertEqual(len(aggregate_daily(rows)),1)
        self.assertEqual(len(aggregate_daily(rows[:-1])),0)
    def test_funding_signs(self):
        funding={"BTC":[{"t":100,"rate":0.001}]}
        self.assertAlmostEqual(funding_return(funding,"BTC",50,150,1),-0.001)
        self.assertAlmostEqual(funding_return(funding,"BTC",50,150,-1),0.001)
    def test_short_return_is_linear(self):
        self.assertAlmostEqual(short_price_return(100.0,90.0),0.10)
        self.assertAlmostEqual(short_price_return(100.0,110.0),-0.10)
    def test_gate_requires_minimum_days(self):
        rows=[{"net_return_pct":0.2} for _ in range(20)]
        self.assertFalse(summarize(rows,0.0012,"test")["robustness_gate"])
if __name__=="__main__": unittest.main()
