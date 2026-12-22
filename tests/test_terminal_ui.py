from terminal_ui import (
    render_terminal_home,
    render_market,
    terminal_home_keyboard,
    market_keyboard,
    section_keyboard,
    render_risk_page,
    render_settings_page,
    render_coin_overview,
    render_technical_details,
)


def sample_states():
    return {
        "BTC": {"coin": "BTC", "status": "LONG", "price": 65000.0, "change_24h": 2.4, "ok": True, "score": 82},
        "ETH": {"coin": "ETH", "status": "WAIT", "price": 3200.0, "change_24h": -0.5, "ok": True},
        "SOL": {"coin": "SOL", "status": "NONE", "price": 150.0, "change_24h": 0.1, "ok": True},
    }


def callbacks(markup):
    return {
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data is not None
    }


def test_home_dashboard_summarizes_market_states():
    text = render_terminal_home(sample_states())
    assert "\n" in text
    assert "CRYPTO DESK" in text
    assert "Сетапы: <b>1</b>" in text
    assert "Внимание: <b>1</b>" in text
    assert "BTC" in text
    assert "LONG" in text


def test_home_keyboard_has_all_primary_sections():
    assert callbacks(terminal_home_keyboard(sample_states())) == {
        "market", "signals", "risk", "journal", "analytics",
        "settings", "coins", "refresh", "more", "legend", "upscale_info",
    }


def test_market_page_groups_directional_and_waiting_statuses():
    text = render_market(sample_states())
    assert "ОБЗОР РЫНКА" in text
    assert "LONG" in text
    assert "ЖДЁМ ПОДТВЕРЖДЕНИЕ" in text


def test_market_keyboard_contains_all_coin_cards_and_navigation():
    assert callbacks(market_keyboard(sample_states())) == {
        "coin:BTC", "coin:ETH", "coin:SOL", "market_refresh", "back",
    }


def test_section_keyboard_keeps_navigation_available():
    assert callbacks(section_keyboard()) == {
        "market", "signals", "risk", "journal", "analytics", "settings", "back",
    }


def test_risk_and_settings_pages_are_transparent_about_configuration():
    risk_text = render_risk_page()
    settings_text = render_settings_page()
    assert "Размер позиции считается от стопа" in risk_text
    assert "только Upscale Demo" in settings_text
    assert "85/100+" in settings_text


def test_coin_overview_shows_status_price_and_signal_disclaimer():
    text = render_coin_overview(sample_states()["BTC"])
    assert "BTC" in text
    assert "LONG" in text
    assert "$65,000.00" in text
    assert "не команду на вход" in text


def test_technical_details_explain_indicators_without_forcing_an_entry():
    state = {
        "coin": "ETH", "ok": True, "rsi": 72.1, "macd_desc": "Бычье пересечение",
        "ema_desc": "Цена выше EMA20 и EMA50", "volume_desc": "Объём выше среднего",
        "atr": 125.0, "atr_pct": 1.8,
    }
    text = render_technical_details(state)
    assert "RSI (14)" in text and "перегрет" in text
    assert "MACD" in text and "EMA" in text and "ATR (14)" in text
    assert "не самостоятельный сигнал" in text


def test_coin_pages_handle_missing_market_data():
    state = {"coin": "SOL", "status": "NONE", "ok": False}
    assert "недоступны" in render_coin_overview(state)
    assert "недоступны" in render_technical_details(state)
