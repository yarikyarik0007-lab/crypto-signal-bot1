import unittest
from research_xsec_momentum_vol_target import btc_vol_and_exposure, short_price_return, summarize

class VolTargetTests(unittest.TestCase):
    def test_exposure_is_capped_at_one(self):
        bars=[{"c":100.0} for _ in range(25)]
        vol, exposure=btc_vol_and_exposure(bars,24)
        self.assertEqual(exposure,1.0)
    def test_exposure_scales_down_in_high_volatility(self):
        closes=[100.0]
        for i in range(1,25):
            closes.append(closes[-1]*(1.05 if i%2 else 0.95))
        bars=[{"c":x} for x in closes]
        vol, exposure=btc_vol_and_exposure(bars,24)
        self.assertGreater(vol,0.40)
        self.assertLess(exposure,1.0)
        self.assertGreater(exposure,0.0)
    def test_short_return_is_linear_not_inverse_ratio(self):
        self.assertAlmostEqual(short_price_return(100.0,90.0),0.10)
        self.assertAlmostEqual(short_price_return(100.0,110.0),-0.10)
    def test_summary_requires_enough_periods(self):
        rows=[{"net_return_pct":0.2,"gross_exposure":0.5} for _ in range(10)]
        self.assertFalse(summarize(rows,0.0012,"test")["robustness_gate"])

if __name__=="__main__": unittest.main()
