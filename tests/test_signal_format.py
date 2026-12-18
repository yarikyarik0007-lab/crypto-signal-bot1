from signal_format import format_signal_message


def _signal(direction="LONG"):
    if direction == "LONG":
        return {
            "coin": "XRP",
            "direction": "LONG",
            "entry_price": 0.7704,
            "sl_price": 0.76193375,
            "tp_price": 0.7873325,
            "score": 75,
            "analysis": [
                {"key": "trend", "passed": True, "detail": "TREND_UP"},
                {"key": "level", "passed": True, "detail": "уровень 0.7629"},
                {"key": "volume", "passed": False, "detail": "0.68×"},
                {"key": "rsi", "passed": True, "detail": "RSI 54.9"},
                {"key": "macd", "passed": False, "detail": "нет подтверждения"},
                {"key": "poc", "passed": True, "detail": "POC 0.76161875"},
                {"key": "atr", "passed": True, "detail": "стоп 0.79%"},
            ],
        }
    return {
        "coin": "SUI",
        "direction": "SHORT",
        "entry_price": 0.5267,
        "sl_price": 0.53025451,
        "tp_price": 0.51959098,
        "score": 82,
    }


def test_long_message_is_compact_and_has_correct_risk_levels():
    message = format_signal_message(_signal("LONG"))
    assert "XRP · 🟢 ЛОНГ" in message
    assert "0.7704" in message
    assert "−1.10%" in message and "+2.20%" in message
    assert "Риск / прибыль: <b>1 : 2.00</b>" in message
    assert "Условия: <b>75/100</b>" in message
    assert "Тренд 1ч: восходящий" in message
    assert "Объём: 0.68× от среднего" in message
    assert "MACD: нет подтверждения" in message
    assert "Ждём роста цены до 0.7704." in message
    assert "Не догоняй рынок." in message
    assert "бот не открывает сделки" in message
    assert "не вероятность прибыли" in message


def test_short_message_uses_opposite_percent_signs():
    message = format_signal_message(_signal("SHORT"))
    assert "SUI · 🔴 ШОРТ" in message
    assert "+0.67%" in message and "−1.35%" in message
    assert "Ждём снижения цены до 0.5267." in message


def test_invalid_price_order_is_rejected():
    signal = _signal("LONG")
    signal["sl_price"] = 0.8
    try:
        format_signal_message(signal)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid signal ordering should be rejected")
