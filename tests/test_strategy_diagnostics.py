import unittest

from strategy_diagnostics import format_signal_funnel


class SignalFunnelTests(unittest.TestCase):
    def test_summarizes_filter_reasons_and_signal_creation(self):
        text = format_signal_funnel([
            {
                "coin": "BTC",
                "result": "FILTERED",
                "details": '{"volume_below_1.2x": 1}',
                "score": 82,
            },
            {
                "coin": "ETH",
                "result": "FILTERED",
                "details": {"volume_below_1.2x": 1},
                "score": 75,
            },
            {
                "coin": "SOL",
                "result": "SIGNAL_FOUND",
                "details": {},
                "score": 91,
            },
            {
                "coin": "SOL",
                "result": "SIGNAL_CREATED",
                "details": {"signal_id": 123},
                "score": 91,
            },
        ])
        self.assertIn("Проверок: <b>4</b>", text)
        self.assertIn("Сетапы найдены: <b>2</b>", text)
        self.assertIn("Сигналы созданы: <b>1</b>", text)
        self.assertIn("Объём ниже 1,2×: <b>2</b>", text)

    def test_empty_funnel_is_clear(self):
        text = format_signal_funnel([])
        self.assertIn("Диагностических записей пока нет", text)


if __name__ == "__main__":
    unittest.main()
