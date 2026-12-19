import unittest
from research_time_series_momentum import summarize

class TimeSeriesMomentumTests(unittest.TestCase):
    def test_requires_twenty_active_periods(self):
        rows=[{"net_return_pct":0.2,"active_assets":1} for _ in range(10)]
        self.assertFalse(summarize(rows,0.0012,"test")["robustness_gate"])
    def test_no_trade_periods_count_in_calendar_curve(self):
        rows=[{"net_return_pct":0.3,"active_assets":1} if i<25 else {"net_return_pct":0.0,"active_assets":0} for i in range(30)]
        result=summarize(rows,0.0012,"test")
        self.assertEqual(result["holding_periods"],30)
        self.assertEqual(result["active_periods"],25)
    def test_losing_sequence_fails(self):
        rows=[{"net_return_pct":-0.2,"active_assets":1} for _ in range(25)]
        self.assertFalse(summarize(rows,0.0012,"test")["robustness_gate"])

if __name__=="__main__": unittest.main()
