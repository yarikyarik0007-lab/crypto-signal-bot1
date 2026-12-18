import unittest

from research_h4_regime import H1_MS, H4_MS, aggregate_closed_4h, classify_regime


class RegimeDiagnosticsTests(unittest.TestCase):
    def test_only_complete_aligned_h4_groups_are_kept(self):
        rows = []
        for i in (0, 1, 2, 3, 4, 6, 7):
            rows.append({
                "t": i * H1_MS, "o": 100 + i, "h": 102 + i,
                "l": 99 + i, "c": 101 + i, "v": 10,
            })
        result = aggregate_closed_4h(rows)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["t"], 0)
        self.assertEqual(result[0]["o"], 100)
        self.assertEqual(result[0]["c"], 104)
        self.assertEqual(result[0]["v"], 40)

    def test_regime_classification(self):
        self.assertEqual(classify_regime(110, 100, 25), "H4_UP_TREND")
        self.assertEqual(classify_regime(90, 100, 25), "H4_DOWN_TREND")
        self.assertEqual(classify_regime(110, 100, 12), "H4_SIDEWAYS")
        self.assertEqual(classify_regime(None, 100, 25), "H4_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
