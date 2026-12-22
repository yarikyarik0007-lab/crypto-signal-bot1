import unittest

from tradingview_webhook import (
    InvalidWebhook,
    UnauthorizedWebhook,
    validate_tradingview_alert,
)


TOKEN = "test_only_token_0123456789_abcdef"
BASE = {
    "token": TOKEN,
    "source": "CRYPTO_DESK_ZONES",
    "event": "ENTRY_LEVEL_CROSS",
    "ticker": "BINGX:BTCUSDT.P",
    "interval": "15",
    "direction": "LONG",
    "price": 100.5,
    "entry": 100.0,
    "stop": 98.0,
    "take": 104.0,
    "bar_time_ms": 1797972300000,
}


class TradingViewWebhookTests(unittest.TestCase):
    def test_valid_long_alert_is_normalized(self):
        alert = validate_tradingview_alert(BASE, TOKEN)
        self.assertEqual(alert["coin"], "BTC")
        self.assertEqual(alert["direction"], "LONG")
        self.assertEqual(alert["timeframe"], "15")
        self.assertNotIn("token", alert)

    def test_valid_short_alert(self):
        payload = {
            **BASE,
            "direction": "SHORT",
            "price": 99.5,
            "entry": 100.0,
            "stop": 102.0,
            "take": 96.0,
        }
        self.assertEqual(
            validate_tradingview_alert(payload, TOKEN)["direction"], "SHORT"
        )

    def test_rejects_wrong_token(self):
        with self.assertRaises(UnauthorizedWebhook):
            validate_tradingview_alert({**BASE, "token": "wrong"}, TOKEN)

    def test_rejects_non_bingx_or_unapproved_coin(self):
        for ticker in ("BINANCE:BTCUSDT.P", "BINGX:UNKNOWNUSDT.P", "BINGX:BTCUSDT"):
            with self.subTest(ticker=ticker):
                with self.assertRaises(InvalidWebhook):
                    validate_tradingview_alert({**BASE, "ticker": ticker}, TOKEN)

    def test_rejects_wrong_timeframe(self):
        with self.assertRaises(InvalidWebhook):
            validate_tradingview_alert({**BASE, "interval": "60"}, TOKEN)

    def test_rejects_incorrect_long_levels(self):
        with self.assertRaises(InvalidWebhook):
            validate_tradingview_alert({**BASE, "stop": 101.0}, TOKEN)

    def test_rejects_non_finite_price(self):
        with self.assertRaises(InvalidWebhook):
            validate_tradingview_alert({**BASE, "price": float("nan")}, TOKEN)

    def test_rejects_missing_or_malformed_token_configuration(self):
        with self.assertRaises(InvalidWebhook):
            validate_tradingview_alert(BASE, "")
        with self.assertRaises(InvalidWebhook):
            validate_tradingview_alert(BASE, "short")


if __name__ == "__main__":
    unittest.main()
