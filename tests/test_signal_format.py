from signal_format import format_signal_message


def _signal(direction="LONG"):
    if direction == "LONG":
        return {"coin":"ZEC","direction":"LONG","entry_price":678.48,"sl_price":661.31,"tp_price":712.82,"score":90,
            "analysis":[{"key":"trend","passed":True,"detail":"TREND_UP"},{"key":"volume","passed":True,"detail":"1.90×"},{"key":"rsi","passed":True,"detail":"RSI 52.0"},{"key":"macd","passed":False,"detail":"нет подтверждения"}]}
    return {"coin":"SUI","direction":"SHORT","entry_price":0.5267,"sl_price":0.53025451,"tp_price":0.51959098,"score":82}


def test_long_message_has_correct_percentages_and_trigger_order():
    message = format_signal_message(_signal("LONG"))
    assert "ZEC · ЛОНГ" in message
    assert "−2.53%" in message and "+5.06%" in message
    assert "Риск / прибыль: <b>1 : 2.00</b>" in message
    assert "Объём: 1.90× от среднего" in message
    assert "MACD: пока нет подтверждения" in message
    assert "Buy Stop-Market" in message
    assert "бот не открывает сделки" in message
    assert "закрытым свечам 15м" in message
    assert "не вероятность выигрыша" in message


def test_short_message_uses_opposite_percent_signs():
    message = format_signal_message(_signal("SHORT"))
    assert "SUI · ШОРТ" in message
    assert "+0.67%" in message and "−1.35%" in message
    assert "Sell Stop-Market" in message


def test_invalid_price_order_is_rejected():
    signal = _signal("LONG")
    signal["sl_price"] = 700
    try:
        format_signal_message(signal)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid signal ordering should be rejected")
