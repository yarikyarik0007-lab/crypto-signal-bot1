import unittest
from zone_retest_assistant import _ema, _rejection, _validate, M15_MS


class ZoneRetestAssistantTests(unittest.TestCase):
    def test_ema_requires_full_window(self):
        self.assertIsNone(_ema([1.0, 2.0], 3))
        self.assertAlmostEqual(_ema([1.0, 2.0, 3.0], 2), 2.5)

    def test_rejection_requires_directional_close_and_body(self):
        self.assertTrue(_rejection({"o": 10, "h": 12, "l": 9, "c": 11.5}, "LONG"))
        self.assertFalse(_rejection({"o": 10, "h": 12, "l": 9, "c": 10.2}, "LONG"))
        self.assertTrue(_rejection({"o": 11.5, "h": 12, "l": 9, "c": 9.5}, "SHORT"))

    def test_validation_rejects_gap(self):
        bars = [{"t": i * M15_MS, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10}
                for i in range(40)]
        bars[-1]["t"] += M15_MS
        self.assertEqual(_validate(bars, M15_MS, 30, 32), "пропуск свечей в рабочем окне")

    def test_validation_rejects_duplicate_timestamp(self):
        bars = [{"t": i * M15_MS, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10}
                for i in range(40)]
        bars[-1]["t"] = bars[-2]["t"]
        self.assertEqual(_validate(bars, M15_MS, 30, 32), "дубликат или нарушение порядка свечей")


if __name__ == "__main__":
    unittest.main()
