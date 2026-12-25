import unittest
from zone_retest_assistant import (
    _closed_asof, _ema, _rejection, _validate, M15_MS, H1_MS, H4_MS,
)


def bars(count, interval, start=0):
    return [
        {"t": start + i * interval, "o": 10, "h": 12, "l": 9, "c": 11, "v": 10}
        for i in range(count)
    ]


class ZoneRetestAssistantTests(unittest.TestCase):
    def test_ema_requires_full_window(self):
        self.assertIsNone(_ema([1.0, 2.0], 3))
        self.assertAlmostEqual(_ema([1.0, 2.0, 3.0], 2), 2.5)

    def test_rejection_requires_directional_close_and_body(self):
        self.assertTrue(_rejection({"o": 10, "h": 12, "l": 9, "c": 11.5}, "LONG"))
        self.assertFalse(_rejection({"o": 10, "h": 12, "l": 9, "c": 10.2}, "LONG"))
        self.assertTrue(_rejection({"o": 11.5, "h": 12, "l": 9, "c": 9.5}, "SHORT"))

    def test_validation_rejects_gap(self):
        data = bars(40, M15_MS)
        data[-1]["t"] += M15_MS
        self.assertEqual(_validate(data, M15_MS, 30, 32), "пропуск свечей в рабочем окне")

    def test_validation_rejects_duplicate_timestamp(self):
        data = bars(40, M15_MS)
        data[-1]["t"] = data[-2]["t"]
        self.assertEqual(_validate(data, M15_MS, 30, 32), "дубликат или нарушение порядка свечей")

    def test_validation_checks_entire_zone_lookback(self):
        data = bars(240, H1_MS)
        data[5]["h"] = 8
        self.assertEqual(_validate(data, H1_MS, 50, 240), "некорректные OHLC или объём свечи")

    def test_validation_rejects_negative_volume(self):
        data = bars(40, M15_MS)
        data[-1]["v"] = -1
        self.assertEqual(_validate(data, M15_MS, 30, 32), "некорректные OHLC или объём свечи")

    def test_closed_asof_discards_forming_higher_timeframe_bars(self):
        cutoff = 12 * H1_MS
        h1 = bars(14, H1_MS)
        h4 = bars(5, H4_MS)
        self.assertEqual(_closed_asof(h1, H1_MS, cutoff)[-1]["t"], 11 * H1_MS)
        self.assertEqual(_closed_asof(h4, H4_MS, cutoff)[-1]["t"], 8 * H1_MS)

    def test_close_time_alignment_at_11am_uses_4h_bar_closed_at_8am(self):
        cutoff = 11 * H1_MS
        h4 = bars(5, H4_MS)
        closed = _closed_asof(h4, H4_MS, cutoff)
        self.assertEqual(closed[-1]["t"], 4 * H1_MS)


if __name__ == "__main__":
    unittest.main()
