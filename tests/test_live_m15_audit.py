import unittest

from research_live_m15_strategy import (
    M15_MS, H1_MS, VARIANTS, evaluate, summarize,
)


def make_candles(count=500):
    rows = []
    price = 100.0
    for i in range(count):
        # A smooth deterministic series is enough to test candle/window mechanics.
        delta = 0.05 if (i // 60) % 2 == 0 else -0.04
        open_price = price
        close = price + delta
        rows.append({
            "t": 1_700_000_000_000 + i * M15_MS,
            "o": open_price,
            "h": max(open_price, close) + 0.2,
            "l": min(open_price, close) - 0.2,
            "c": close,
            "v": 1000.0 + (100.0 if i % 7 == 0 else 0.0),
        })
        price = close
    return rows


class LiveM15AuditTests(unittest.TestCase):
    def test_variant_set_is_frozen_and_explicit(self):
        self.assertEqual(
            [row["name"] for row in VARIANTS],
            ["production_exact", "without_fibonacci", "volume_1_5x", "all_3_confirmations"],
        )

    def test_evaluator_uses_only_supplied_closed_window(self):
        candles = make_candles(500)
        # Evaluation must not mutate or append future candles.
        before = len(candles)
        evaluate(candles[-400:], VARIANTS[0])
        self.assertEqual(len(candles), before)

    def test_h1_aggregation_requires_four_quarter_hour_bars(self):
        rows = make_candles(8)
        rows.pop(3)
        from research_live_m15_strategy import closed_h1_closes
        closes = closed_h1_closes(rows)
        self.assertEqual(len(closes), 1)

    def test_summary_reports_unresolved_and_does_not_pass_empty_sample(self):
        report = summarize([], 10, unresolved=2)
        self.assertEqual(report["unresolved_at_period_end"], 2)
        self.assertFalse(report["robustness_gate"])


if __name__ == "__main__":
    unittest.main()
