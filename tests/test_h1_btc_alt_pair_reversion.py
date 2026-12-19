import math
import unittest

from research_h1_btc_alt_pair_reversion import (
    BETA_LOOKBACK, H1_MS, M15_MS, aggregate_h1, beta_at,
    rolling_beta_and_z_inputs, summarize, estimated_stop_risk_pct,
)


def m15_rows(count=8):
    base = (1_700_000_000_000 // H1_MS) * H1_MS
    return [
        {"t": base + i * M15_MS, "o": 100+i, "h": 102+i,
         "l": 99+i, "c": 101+i, "v": 10}
        for i in range(count)
    ]


def price_rows(log_values):
    return [{"t": i * H1_MS, "o": math.exp(x), "h": math.exp(x),
             "l": math.exp(x), "c": math.exp(x), "v": 1}
            for i, x in enumerate(log_values)]


class PairReversionTests(unittest.TestCase):
    def test_only_complete_aligned_h1_bars_are_aggregated(self):
        rows = m15_rows(12)
        rows.pop(1)
        result = aggregate_h1(rows)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["t"] % H1_MS, 0)
        self.assertEqual(result[0]["v"], 40)

    def test_rolling_beta_recovers_known_linear_hedge_ratio(self):
        btc_log = [0.001 * ((i % 7) - 3) + i * 0.0001 for i in range(BETA_LOOKBACK + 2)]
        alt_log = [0.3 + 2.0 * x for x in btc_log]
        data = rolling_beta_and_z_inputs(price_rows(alt_log), price_rows(btc_log))
        self.assertAlmostEqual(beta_at(data, BETA_LOOKBACK), 2.0, places=6)

    def test_near_stop_entries_are_rejected_by_minimum_risk_floor(self):
        near_stop = estimated_stop_risk_pct(3.49, 3.5, 0.01, 1.0)
        ordinary_entry = estimated_stop_risk_pct(2.0, 3.5, 0.01, 1.0)
        self.assertLess(near_stop, 0.005)
        self.assertGreaterEqual(ordinary_entry, 0.005)

    def test_empty_sample_never_passes_gate(self):
        result = summarize([], 30, 0, 0)
        self.assertFalse(result["robustness_gate"])
        self.assertEqual(result["trades"], 0)


if __name__ == "__main__":
    unittest.main()
