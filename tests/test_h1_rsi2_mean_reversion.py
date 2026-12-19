import unittest

from research_h1_rsi2_mean_reversion import (
    COOLDOWN_H1, H1_MS, M15_MS, VARIANTS, aggregate_h1, rsi2, summarize,
)


def m15_rows(count=8):
    base = (1_700_000_000_000 // H1_MS) * H1_MS
    return [
        {"t": base + i * M15_MS, "o": 100 + i, "h": 102 + i,
         "l": 99 + i, "c": 101 + i, "v": 10}
        for i in range(count)
    ]


class H1Rsi2Tests(unittest.TestCase):
    def test_only_complete_aligned_h1_bars_are_aggregated(self):
        rows = m15_rows(12)
        rows.pop(1)
        result = aggregate_h1(rows)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["t"] % H1_MS, 0)
        self.assertEqual(result[0]["v"], 40)

    def test_rsi2_extremes(self):
        self.assertEqual(rsi2([3.0, 2.0, 1.0]), 0.0)
        self.assertEqual(rsi2([1.0, 2.0, 3.0]), 100.0)
        self.assertEqual(rsi2([1.0, 1.0, 1.0]), 50.0)

    def test_variants_are_fixed_and_predeclared(self):
        self.assertEqual(VARIANTS, (
            "rsi2_long_uptrend",
            "rsi2_symmetric_trend",
            "rsi2_symmetric_unfiltered",
        ))

    def test_fixed_cooldown_is_four_hours(self):
        self.assertEqual(COOLDOWN_H1, 4)

    def test_empty_sample_never_passes_gate(self):
        result = summarize([], 30, 0, 0)
        self.assertFalse(result["robustness_gate"])
        self.assertEqual(result["trades"], 0)


if __name__ == "__main__":
    unittest.main()
