import os
import unittest
from decimal import Decimal
from unittest.mock import patch

from upscale_readonly import (
    UpscaleAPIError,
    _fp9,
    _select_demo_account,
    build_demo_order_preview,
)


class UpscaleReadOnlyTests(unittest.TestCase):
    def test_fp9_uses_decimal(self):
        self.assertEqual(_fp9("10131010000000"), Decimal("10131.01"))

    def test_demo_selection_fails_closed_when_multiple_accounts(self):
        accounts = [
            {"accountId": "demo-a", "type": "demo", "status": "active", "apiTrading": True},
            {"accountId": "demo-b", "type": "demo", "status": "active", "apiTrading": True},
        ]
        with self.assertRaises(UpscaleAPIError):
            _select_demo_account(accounts)

    def test_demo_selection_ignores_real_and_inactive_accounts(self):
        accounts = [
            {"accountId": "real-a", "type": "real", "status": "active", "apiTrading": True},
            {"accountId": "demo-a", "type": "demo", "status": "inactive", "apiTrading": True},
            {"accountId": "demo-b", "type": "demo", "status": "active", "apiTrading": True},
        ]
        self.assertEqual(_select_demo_account(accounts)["accountId"], "demo-b")

    def test_order_preview_requires_exact_allowlisted_demo_id(self):
        account = {"accountId": "demo-a", "type": "demo", "status": "active", "apiTrading": True}
        market = {
            "id": "market-btc",
            "config": {"baseAsset": "BTC"},
            "state": {"indexPrice": "100000000000000"},
            "settings": {"isClosed": False, "isPaused": False, "isCloseOnly": False},
        }
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": ""}):
            with self.assertRaises(UpscaleAPIError):
                build_demo_order_preview(
                    account, market, "long", Decimal("10"), Decimal("1"),
                    Decimal("99000"), Decimal("101000"),
                )

    def test_order_preview_is_only_a_preview(self):
        account = {"accountId": "demo-a", "type": "demo", "status": "active", "apiTrading": True}
        market = {
            "id": "market-btc",
            "config": {"baseAsset": "BTC"},
            "state": {"indexPrice": "100000000000000"},
            "settings": {"isClosed": False, "isPaused": False, "isCloseOnly": False},
        }
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": "demo-a"}):
            preview = build_demo_order_preview(
                account, market, "long", Decimal("10"), Decimal("1"),
                Decimal("99000"), Decimal("101000"),
            )
        self.assertEqual(preview["execution"], "DISABLED_PREVIEW_ONLY")
        self.assertNotIn("order", preview)


if __name__ == "__main__":
    unittest.main()
