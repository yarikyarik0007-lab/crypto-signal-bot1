import unittest

from zone_strategy_v12 import _bollinger, _heikin_ashi_last, _mfi, _rsi


def candle(o, h, l, c, v=100.0):
    return {"o": o, "h": h, "l": l, "c": c, "v": v}


class StrategyVariantIndicatorTests(unittest.TestCase):
    def test_heikin_ashi_uses_only_supplied_closed_candles(self):
        candles = [
            candle(100, 102, 99, 101),
            candle(101, 104, 100, 103),
            candle(103, 106, 102, 105),
        ]
        previous, latest = _heikin_ashi_last(candles)
        self.assertGreater(latest[1], latest[0])
        self.assertGreater(latest[1], previous[1])

    def test_bollinger_flat_market_has_zero_width(self):
        candles = [candle(100, 100, 100, 100) for _ in range(20)]
        self.assertEqual(_bollinger(candles), (100.0, 100.0))

    def test_rsi_flat_market_is_neutral(self):
        candles = [candle(100, 101, 99, 100) for _ in range(20)]
        self.assertEqual(_rsi(candles), 50.0)

    def test_mfi_flat_market_is_neutral(self):
        candles = [candle(100, 101, 99, 100) for _ in range(20)]
        self.assertEqual(_mfi(candles), 50.0)

    def test_indicators_require_enough_history(self):
        candles = [candle(100, 101, 99, 100) for _ in range(10)]
        self.assertIsNone(_rsi(candles))
        self.assertIsNone(_mfi(candles))
        self.assertIsNone(_bollinger(candles))


if __name__ == "__main__":
    unittest.main()
