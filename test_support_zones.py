import unittest

from support_zones import analyze_support_resistance


def candles_with_repeated_support():
    candles = []
    for i in range(80):
        low = 100.0 if i in (12, 28, 44) else 102.0
        candles.append({
            "t": i * 900000, "o": 103.0, "h": 105.0,
            "l": low, "c": 103.0, "v": 1000.0,
        })
    candles[-1].update({"o": 101.5, "h": 104.0, "l": 100.5, "c": 102.5})
    return candles


class SupportZoneTests(unittest.TestCase):
    def test_clusters_multiple_confirmed_touches(self):
        result = analyze_support_resistance(candles_with_repeated_support(), "LONG")
        zone = result["selected"]
        self.assertIsNotNone(zone)
        self.assertGreaterEqual(zone["touches"], 2)
        self.assertGreaterEqual(zone["strength"], 55)
        self.assertTrue(result["touched"])
        self.assertAlmostEqual(zone["center"], 100.0, places=5)

    def test_zone_strength_requires_multiple_reactions(self):
        candles = candles_with_repeated_support()
        for i in (12, 28):
            candles[i]["l"] = 102.0
        result = analyze_support_resistance(candles, "LONG")
        zone = result["selected"]
        self.assertTrue(zone is None or zone["touches"] < 2 or zone["strength"] < 55)

    def test_insufficient_history_fails_closed(self):
        result = analyze_support_resistance(candles_with_repeated_support()[:6], "LONG")
        self.assertIsNone(result["selected"])
        self.assertFalse(result["touched"])


if __name__ == "__main__":
    unittest.main()
