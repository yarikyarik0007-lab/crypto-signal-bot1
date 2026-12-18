from signal_format import format_signal_message


def test_long_signal_has_clear_levels_and_risk_reward():
    message = format_signal_message({
        "coin": "XRP",
        "direction": "LONG",
        "entry_price": 0.7704,
        "sl_price": 0.76193375,
        "tp_price": 0.7873325,
        "score": 75,
        "regime": "TREND_UP",
        "reason": "ретест уровня и подтверждение условий",
    })
    assert "XRP · 🟢 LONG" in message
    assert "Оценка условий: <b>75/100</b>" in message
    assert "−1.10%" in message and "+2.20%" in message
    assert "Риск / прибыль: <b>1 : 2.00</b>" in message
    assert "Часовой тренд направлен вверх" in message
    assert "Бот отправляет сигналы, но не открывает реальные сделки." in message


def test_short_signal_has_correct_percent_directions():
    message = format_signal_message({
        "coin": "SUI",
        "direction": "SHORT",
        "entry_price": 0.5267,
        "sl_price": 0.53025451,
        "tp_price": 0.51959098,
    })
    assert "SUI · 🔴 SHORT" in message
    assert "+0.67%" in message and "−1.35%" in message


def test_invalid_price_order_is_rejected():
    try:
        format_signal_message({
            "coin": "XRP",
            "direction": "LONG",
            "entry_price": 0.7704,
            "sl_price": 0.78,
            "tp_price": 0.79,
        })
    except ValueError:
        return
    raise AssertionError("invalid price ordering should be rejected")
