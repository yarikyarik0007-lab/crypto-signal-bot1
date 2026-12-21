import unittest

from upscale_readonly import format_demo_terminal


FP9 = 1_000_000_000


def raw(value):
    return str(int(value * FP9))


def snapshot(risk, api_trading=True):
    return {
        "account": {
            "accountId": "11111111-1111-4111-8111-111111111111",
            "currentPhase": "active_evaluation",
            "apiTrading": api_trading,
        },
        "risk": {
            "currentBalance": raw(10000),
            "currentEquity": raw(10000),
            **risk,
        },
        "markets": [],
        "positions": [],
        "orders": [],
    }


class UpscaleRulesDisplayTests(unittest.TestCase):
    def test_displays_consistency_ratio_and_api_60_second_rule(self):
        text = format_demo_terminal(snapshot({
            "tradingDays": 3,
            "consistencyRuleApplies": True,
            "consistencyRuleMet": True,
            "consistencyRuleRatio": raw(0.25),
            "consistencyRuleLimit": raw(0.30),
            "maxPeriodDailyEquityDelta": raw(250),
            "maxPeriodDailyEquityDeltaAt": "2026-12-20T00:00:00Z",
        }))
        self.assertIn("Торговых дней в периоде: 3", text)
        self.assertIn("Правило 30%", text)
        self.assertIn("25.0%", text)
        self.assertIn("30.0%", text)
        self.assertIn("выполнено", text)
        self.assertIn("60 сек.", text)
        self.assertIn("Лучший день периода", text)

    def test_handles_not_yet_calculated_consistency_rule(self):
        text = format_demo_terminal(snapshot({
            "tradingDays": 0,
            "consistencyRuleApplies": True,
            "consistencyRuleMet": None,
            "consistencyRuleRatio": None,
            "consistencyRuleLimit": raw(0.30),
            "maxPeriodDailyEquityDelta": None,
        }))
        self.assertIn("ожидает данных прибыльного периода", text)

    def test_hides_api_rules_when_not_enabled(self):
        text = format_demo_terminal(snapshot({
            "consistencyRuleApplies": False,
        }, api_trading=False))
        self.assertIn("Правило 30%: не применяется", text)
        self.assertNotIn("ПРАВИЛА API TRADING", text)


if __name__ == "__main__":
    unittest.main()
