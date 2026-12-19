import unittest
from research_xsec_momentum_3day_hold import summarize, short_price_return

class ThreeDayHoldTests(unittest.TestCase):
    def test_requires_minimum_periods(self):
        rows=[{"net_return_pct":0.2} for _ in range(10)]
        self.assertFalse(summarize(rows,0.0012,"test")["robustness_gate"])
    def test_negative_mean_fails(self):
        rows=[{"net_return_pct":-0.2} for _ in range(25)]
        self.assertFalse(summarize(rows,0.0012,"test")["robustness_gate"])
    def test_profitable_period_sequence_passes_gate(self):
        rows=[{"net_return_pct":0.3} if i%2==0 else {"net_return_pct":-0.1} for i in range(30)]
        self.assertTrue(summarize(rows,0.0012,"test")["robustness_gate"])
    def test_short_return_is_linear(self):
        self.assertAlmostEqual(short_price_return(100.0,90.0),0.10)
        self.assertAlmostEqual(short_price_return(100.0,110.0),-0.10)

if __name__=="__main__": unittest.main()
