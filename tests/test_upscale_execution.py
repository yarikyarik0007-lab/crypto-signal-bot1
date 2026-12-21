import asyncio
import os
import time
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from upscale_execution import (
    UpscaleAPIError,
    assess_account_risk,
    build_order_plan,
    from_fp9,
    to_fp9,
    execute_demo_signal,
)

FP9 = 10**9


def raw(value):
    return str(int(Decimal(str(value)) * FP9))


class UpscaleExecutionTests(unittest.TestCase):
    def setUp(self):
        self.account = {
            "accountId": "11111111-1111-4111-8111-111111111111",
            "type": "demo",
            "status": "active",
            "apiTrading": True,
            "currentPhase": "active_evaluation",
            "initialAccountBalance": raw(10000),
            "maxDailyDrawdown": "5",
            "maxTotalDrawdown": "10",
            "maxTrailingTotalDrawdown": None,
            "antifraudStatus": "normal",
            "availableMarkets": "crypto",
        }
        self.risk = {
            "currentEquity": raw(10131),
            "dayStartEquity": raw(10131),
            "currentBalance": raw(10131),
        }
        self.market = {
            "id": "22222222-2222-4222-8222-222222222222",
            "config": {"baseAsset": "BTC", "category": "crypto"},
            "state": {"indexPrice": raw(1000), "blockTimestamp": int(time.time() * 1000), "vpiSpread": raw("0.0001")},
            "settings": {
                "fee": raw("0.0005"),
                "spreadLimit": raw("0.0005"),
                "maxLeverageByAccount": {"demo": raw(5)},
                "maxOpenNotionalLong": "0",
                "maxOpenNotionalShort": "0",
                "minStopTriggerDistanceRatio": raw("0.001"),
                "maxPriceSpread": raw("0.01"),
                "isClosed": False,
                "isPaused": False,
                "isCloseOnly": False,
            },
            "schedule": {"inPause": False},
        }
        self.signal = {
            "signal_id": 77,
            "direction": "LONG",
            "entry_price": 1000,
            "sl_price": 990,
            "tp_price": 1020,
        }

    def test_fp9_roundtrip(self):
        self.assertEqual(from_fp9(raw(12.345678901)), __import__("decimal").Decimal("12.345678901"))
        self.assertEqual(to_fp9(__import__("decimal").Decimal("12.5")), "12500000000")

    def test_plan_caps_risk_and_leverage(self):
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"]}):
            plan = build_order_plan(self.account, self.risk, self.market, self.signal, [], [])
        self.assertLessEqual(__import__("decimal").Decimal(plan["riskPct"]), __import__("decimal").Decimal("1"))
        self.assertLessEqual(__import__("decimal").Decimal(plan["leverageValue"]), __import__("decimal").Decimal("5"))
        self.assertEqual(plan["sizeMode"], "base")
        self.assertIn("baseSize", plan)
        self.assertIn("stopTriggerPrice", plan)
        self.assertIn("takeTriggerPrice", plan)

    def test_numeric_account_type_leverage_map_uses_most_conservative_cap(self):
        self.market["settings"]["maxLeverageByAccount"] = {
            "0": raw(5), "1": raw(5), "2": raw(2)
        }
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"]}):
            plan = build_order_plan(self.account, self.risk, self.market, self.signal, [], [])
        self.assertEqual(Decimal(plan["leverageValue"]), Decimal("2"))

    def test_invalid_numeric_leverage_map_fails_closed(self):
        self.market["settings"]["maxLeverageByAccount"] = {"0": "not-fp9", "1": raw(5)}
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"]}):
            with self.assertRaises(UpscaleAPIError):
                build_order_plan(self.account, self.risk, self.market, self.signal, [], [])

    def test_real_account_is_rejected(self):
        account = dict(self.account, type="real")
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": account["accountId"]}):
            with self.assertRaises(UpscaleAPIError):
                build_order_plan(account, self.risk, self.market, self.signal, [], [])

    def test_duplicate_market_position_is_rejected(self):
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"]}):
            with self.assertRaises(UpscaleAPIError):
                build_order_plan(
                    self.account, self.risk, self.market, self.signal,
                    [{"market": self.market["id"]}], []
                )

    def test_daily_drawdown_headroom_blocks_entry(self):
        bad_risk = dict(self.risk, currentEquity=raw(9800))
        with self.assertRaises(UpscaleAPIError):
            assess_account_risk(self.account, bad_risk, __import__("decimal").Decimal("101"))

    def test_open_position_without_stop_blocks_new_entry(self):
        position = {
            "idx": "position-1", "status": "opened", "market": "another-market",
            "size": raw(1), "notional": raw(1000),
        }
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"]}):
            with self.assertRaises(UpscaleAPIError):
                build_order_plan(self.account, self.risk, self.market, self.signal, [position], [])

    def test_existing_stop_risk_counts_toward_daily_cap(self):
        position = {
            "idx": "position-1", "status": "opened", "market": "another-market",
            "size": raw(10), "notional": raw(10000),
        }
        stop = {
            "type": "stop", "status": "active", "positionId": "position-1",
            "triggerPrice": raw(985),
        }
        with patch.dict(os.environ, {"UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"]}):
            with self.assertRaises(UpscaleAPIError):
                build_order_plan(self.account, self.risk, self.market, self.signal, [position], [stop])

    def test_missing_phase_limits_fail_closed(self):
        account = dict(self.account, maxDailyDrawdown=None, maxTotalDrawdown=None, maxTrailingTotalDrawdown=None)
        with self.assertRaises(UpscaleAPIError):
            assess_account_risk(account, self.risk, __import__("decimal").Decimal("10"))


if __name__ == "__main__":
    unittest.main()


class UpscaleExecutionPostSubmitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.account = {
            "accountId": "11111111-1111-4111-8111-111111111111",
            "type": "demo", "status": "active", "apiTrading": True,
            "currentPhase": "active_evaluation", "initialAccountBalance": raw(10000),
            "maxDailyDrawdown": "5", "maxTotalDrawdown": "10",
            "maxTrailingTotalDrawdown": None, "antifraudStatus": "normal",
            "availableMarkets": "crypto",
        }
        self.risk = {"currentEquity": raw(10131), "dayStartEquity": raw(10131), "currentBalance": raw(10131)}
        self.market = {
            "id": "22222222-2222-4222-8222-222222222222",
            "config": {"baseAsset": "BTC", "category": "crypto"},
            "state": {"indexPrice": raw(1000), "blockTimestamp": int(time.time() * 1000), "vpiSpread": raw("0.0001")},
            "settings": {
                "fee": raw("0.0005"), "spreadLimit": raw("0.0005"),
                "maxLeverageByAccount": {"demo": raw(5)},
                "maxOpenNotionalLong": "0", "maxOpenNotionalShort": "0",
                "minStopTriggerDistanceRatio": raw("0.001"), "maxPriceSpread": raw("0.01"),
                "isClosed": False, "isPaused": False, "isCloseOnly": False,
            },
            "schedule": {"inPause": False},
        }
        self.signal = {"signal_id": 88, "direction": "LONG", "entry_price": 1000, "sl_price": 990, "tp_price": 1020}

    async def test_executed_order_without_trigger_fields_still_checks_child_protection(self):
        async def fake_api(session, api_key, method, path, body=None, idempotency_key=None):
            if method == "POST":
                return {"id": "order-88", "status": "executed"}
            if path.startswith("/positions/"):
                return [{"idx": "position-88", "status": "opened", "market": self.market["id"],
                         "direction": "long", "size": raw(1)}]
            if path.startswith("/orders/"):
                return [
                    {"id": "sl-88", "type": "stop", "status": "active", "positionId": "position-88"},
                    {"id": "tp-88", "type": "take", "status": "active", "positionId": "position-88"},
                ]
            raise AssertionError((method, path))

        with patch.dict(os.environ, {
            "UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"],
            "UPSCALE_AUTO_TRADING_ENABLED": "true",
        }), patch("upscale_execution._api", new=AsyncMock(side_effect=fake_api)):
            result = await execute_demo_signal(
                object(), "usk_test", self.account, self.risk, self.market,
                self.signal, [], [],
            )
        self.assertEqual(result["order"]["status"], "executed")
        self.assertTrue(result["protectionVerified"])

    async def test_unrecognized_order_status_is_not_reported_as_protected(self):
        async def fake_api(session, api_key, method, path, body=None, idempotency_key=None):
            if method == "POST":
                return {"id": "order-unknown", "status": "pending"}
            raise AssertionError((method, path))

        with patch.dict(os.environ, {
            "UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"],
            "UPSCALE_AUTO_TRADING_ENABLED": "true",
        }), patch("upscale_execution._api", new=AsyncMock(side_effect=fake_api)):
            with self.assertRaisesRegex(UpscaleAPIError, "неподтверждённый статус"):
                await execute_demo_signal(
                    object(), "usk_test", self.account, self.risk, self.market,
                    self.signal, [], [],
                )

    async def test_unprotected_pending_order_is_cancelled(self):
        calls = []

        async def fake_api(session, api_key, method, path, body=None, idempotency_key=None):
            calls.append((method, path))
            if method == "POST":
                return {"id": "pending-88", "status": "active"}
            if method == "GET" and path.startswith("/positions/"):
                return []
            if method == "GET" and path.startswith("/orders/"):
                return [{"id": "pending-88", "type": "market", "status": "active"}]
            if method == "DELETE":
                return None
            raise AssertionError((method, path))

        with patch.dict(os.environ, {
            "UPSCALE_DEMO_ACCOUNT_ID": self.account["accountId"],
            "UPSCALE_AUTO_TRADING_ENABLED": "true",
        }), patch("upscale_execution._api", new=AsyncMock(side_effect=fake_api)):
            with self.assertRaisesRegex(UpscaleAPIError, "заявка отменена"):
                await execute_demo_signal(
                    object(), "usk_test", self.account, self.risk, self.market,
                    self.signal, [], [],
                )
        self.assertIn(("DELETE", "/orders/pending-88"), calls)
