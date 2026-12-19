import unittest
from io import BytesIO

from PIL import Image

from signal_chart import render_signal_chart


def sample_candles(n=40):
    rows = []
    price = 100.0
    for i in range(n):
        open_price = price
        close = price + (0.25 if i % 2 == 0 else -0.15)
        rows.append({
            "t": 1_700_000_000_000 + i * 900_000,
            "o": open_price,
            "h": max(open_price, close) + 0.4,
            "l": min(open_price, close) - 0.4,
            "c": close,
            "v": 1000 + i * 10,
        })
        price = close
    return rows


class SignalChartTests(unittest.TestCase):
    def test_renders_png_with_trade_levels_and_volume(self):
        data = {
            "candles": sample_candles(),
            "zone_level": 100.5,
            "fib_levels": [
                {"ratio": 0.5, "price": 100.2},
                {"ratio": 0.618, "price": 100.1},
            ],
        }
        raw = render_signal_chart("BTC", "LONG", 101.0, 99.0, 105.0, data)
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
        image = Image.open(BytesIO(raw))
        self.assertEqual(image.size, (1280, 720))
        self.assertEqual(image.format, "PNG")

    def test_rejects_bad_trade_levels(self):
        with self.assertRaises(ValueError):
            render_signal_chart("BTC", "LONG", 100, 101, 105, {"candles": sample_candles()})

    def test_rejects_short_history(self):
        with self.assertRaises(ValueError):
            render_signal_chart("BTC", "LONG", 101, 99, 105, {"candles": sample_candles(4)})

    def test_skips_malformed_candles_but_requires_enough_valid(self):
        data = {"candles": sample_candles(10) + [{"t": 0, "o": 0, "h": 0, "l": 0, "c": 0}]}
        raw = render_signal_chart("BTC", "LONG", 101, 99, 105, data)
        self.assertTrue(raw.startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
