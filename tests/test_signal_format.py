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
        "timeframe": "15м / тренд 1ч",
        "entry_status": "Ждать подтверждения; не входить, если цена ушла от уровня",
        "leverage": 3,
        "risk_pct": 0.5,
        "commission_pct": 0.05,
        "slippage_pct": 0.02,
    })
    assert "XRP · 🟢 LONG" in message
    assert "Сила совпадения условий: <b>75/100</b>" in message
    assert "−1.10%" in message and "+2.20%" in message
    assert "Соотношение риск/прибыль: <b>1 : 2.00</b>" in message
    assert "Часовой тренд направлен вверх" in message
    assert "Плечо в расчёте: <b>3×</b> (информационно)" in message
    assert "Риск на сделку от депозита: 0.50%" in message
    assert "комиссия 0.05%" in message
    assert "проскальзывание 0.02%" in message
    assert "не вероятность прибыли" in message
    assert "Вход не догонять" in message
    assert "Бот не открывает сделки и не управляет маржой." in message
    assert "Автоматического исполнения сделок нет" in message
    assert "изолированная маржа" not in message


def test_short_signal_has_correct_percent_directions_and_five_x_test_cap():
    message = format_signal_message({
        "coin": "SUI",
        "direction": "SHORT",
        "entry_price": 0.5267,
        "sl_price": 0.53025451,
        "tp_price": 0.51959098,
    })
    assert "SUI · 🔴 SHORT" in message
    assert "+0.67%" in message and "−1.35%" in message
    assert "Плечо ботом не применяется; тестовые сценарии проверяем до 5×." in message


def test_leverage_above_five_is_rejected():
    try:
        format_signal_message({
            "coin": "BTC",
            "direction": "LONG",
            "entry_price": 100,
            "sl_price": 99,
            "tp_price": 102,
            "leverage": 20,
        })
    except ValueError:
        return
    raise AssertionError("leverage above 5x should be rejected")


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



def test_signal_message_explains_indicators_and_score_components():
    message = format_signal_message({
        "coin": "BTC",
        "direction": "LONG",
        "entry_price": 100,
        "sl_price": 98,
        "tp_price": 104,
        "indicators": {
            "rsi": 55.2,
            "macd_hist": 0.0123,
            "volume_ratio": 1.7,
            "retest_level": 99.5,
            "poc": 99.7,
            "atr_pct": 0.8,
            "ema20_h1": 101,
            "ema50_h1": 99,
        },
        "score_items": [
            {"key": "trend", "title": "Тренд 1ч", "points": 25, "passed": True, "detail": "TREND_UP"},
            {"key": "volume", "title": "Объём", "points": 15, "passed": False, "detail": "1.1×"},
        ],
    })
    assert "ЗНАЧЕНИЯ ИНДИКАТОРОВ" in message
    assert "RSI 15м" in message and "55.2" in message
    assert "Объём / средний" in message and "1.7×" in message
    assert "ИЗ ЧЕГО СЛОЖИЛСЯ SCORE" in message
    assert "Тренд 1ч" in message and "25 б." in message



def test_signal_card_can_show_market_label_and_entry_expiry():
    message = format_signal_message({
        "coin": "BTC",
        "direction": "LONG",
        "entry_price": 100,
        "sl_price": 98,
        "tp_price": 104,
        "market_label": "BingX Perpetual",
        "timeframe": "15м · тренд 1ч",
        "entry_status": "Первая полная свеча 15м; не догонять цену",
    })
    assert "Рынок: <b>BingX Perpetual</b>" in message
    assert "15м · тренд 1ч" in message
    assert "не догонять цену" in message
