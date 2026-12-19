import unittest

from research_h4_strategy_family import H4_MS, M15_MS, aggregate_h4, summarize, STRATEGIES


def rows(count=16):
    out=[]
    for i in range(count):
        t=(1_700_000_000_000//H4_MS)*H4_MS+i*M15_MS
        out.append({"t":t,"o":100+i*0.01,"h":101+i*0.01,"l":99+i*0.01,"c":100.5+i*0.01,"v":10})
    return out


class H4FamilyTests(unittest.TestCase):
    def test_only_complete_aligned_h4_bars_are_aggregated(self):
        candles=rows(32)
        candles.pop(3)
        result=aggregate_h4(candles)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["t"], candles[0]["t"]//H4_MS*H4_MS+H4_MS)

    def test_strategy_family_is_predeclared(self):
        self.assertEqual(STRATEGIES,("trend_pullback","range_mean_reversion","adx_donchian_breakout"))

    def test_empty_sample_cannot_pass_gate(self):
        result=summarize([],30,0,0)
        self.assertFalse(result["robustness_gate"])
        self.assertEqual(result["trades"],0)


if __name__ == "__main__":
    unittest.main()
