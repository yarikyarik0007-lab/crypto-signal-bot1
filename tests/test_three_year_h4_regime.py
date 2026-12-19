import unittest

from research_h4_regime import H4_MS, H1_MS, latest_completed_h4_open, classify_regime
from research_three_year_h4_regime import evaluate


class ThreeYearRegimeTests(unittest.TestCase):
    def test_only_last_fully_closed_h4_bar_is_selected(self):
        # H1 bar 05:00-06:00 must not use the still-forming 04:00 H4 bar.
        self.assertEqual(latest_completed_h4_open(5 * H1_MS), 0)
        # H1 bar 07:00-08:00 can use the 04:00 H4 bar after it closes.
        self.assertEqual(latest_completed_h4_open(7 * H1_MS), H4_MS)

    def test_missing_regime_inputs_are_unavailable(self):
        self.assertEqual(classify_regime(None, 1, 20), "H4_UNAVAILABLE")
        self.assertEqual(classify_regime(2, 1, None), "H4_UNAVAILABLE")

    def test_regime_classifier_is_fixed(self):
        self.assertEqual(classify_regime(2, 1, 25), "H4_UP_TREND")
        self.assertEqual(classify_regime(1, 2, 25), "H4_DOWN_TREND")
        self.assertEqual(classify_regime(2, 1, 17), "H4_SIDEWAYS")


if __name__ == "__main__":
    unittest.main()
