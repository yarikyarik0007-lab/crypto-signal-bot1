import unittest
from research_h1_failed_breakout import make_signal, prepare, aggregate, metrics

class FailedBreakoutTests(unittest.TestCase):
    def test_aggregate_requires_four_contiguous_m15(self):
        rows=[{"t":i*900000,"o":1,"h":2,"l":.5,"c":1.5,"v":3} for i in range(4)]
        self.assertEqual(len(aggregate(rows)),1)
        self.assertEqual(len(aggregate(rows[:3])),0)

    def test_no_signal_without_volume_expansion(self):
        rows=[]
        for i in range(240):
            p=100+i*.01
            rows.append({"t":i*3600000,"o":p,"h":p+1,"l":p-1,"c":p,"v":100})
        ind=prepare(rows)
        self.assertIsNone(make_signal(rows,ind,230))

    def test_metrics_after_costs(self):
        ts=[{"gross_r":2,"entry":100,"risk":1,"reason":"target"},{"gross_r":-1,"entry":100,"risk":1,"reason":"stop"}]
        m=metrics(ts,.0012)
        self.assertEqual(m["trades"],2)
        self.assertLess(m["net_r"],1)

if __name__=="__main__":unittest.main()
