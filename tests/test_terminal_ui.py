from terminal_ui import (
    render_terminal_home,
    render_market,
    terminal_home_keyboard,
    market_keyboard,
    render_risk_page,
    render_settings_page,
)


def sample_states():
    return {
        "BTC": {"coin": "BTC", "status": "LONG", "price": 65000.0, "change_24h": 2.4, "ok": True, "score": 82},
        "ETH": {"coin": "ETH", "status": "WAIT", "price": 3200.0, "change_24h": -0.5, "ok": True},
        "SOL": {"coin": "SOL", "status": "NONE", "price": 150.0, "change_24h": 0.1, "ok": True},
    }


def test_home_dashboard_summarizes_market_states():
    text = render_terminal_home(sample_states())
    assert "CRYPTO DESK" in text
    assert "Активные сетапы: <b>1</b>" in text
    assert "В ожидании: <b>1</b>" in text
    assert "BTC" in text


def test_home_keyboard_has_primary_sections():
    markup = terminal_home_keyboard(sample_states())
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert {"market", "signals", "risk", "journal", "analytics", "settings"} <= set(callbacks)


def test_market_page_groups_directional_and_waiting_statuses():
    text = render_market(sample_states())
    assert "ОБЗОР РЫНКА" in text
    assert "LONG" in text
    assert "Ждём подтверждение" in text


def test_market_keyboard_contains_all_coin_cards():
    markup = market_keyboard(sample_states())
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert {"coin:BTC", "coin:ETH", "coin:SOL"} <= set(callbacks)


def test_risk_and_settings_pages_are_transparent_about_unconfigured_values():
    assert "не будет придумывать размер позиции" in render_risk_page()
    assert "без автоторговли" in render_settings_page()
