from terminal_ui import (
    render_terminal_home,
    render_market,
    terminal_home_keyboard,
    market_keyboard,
    section_keyboard,
    render_risk_page,
    render_settings_page,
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
    assert "\\n" in text
    assert "CRYPTO DESK" in text
    assert "Сетапы: <b>1</b>" in text
    assert "Внимание: <b>1</b>" in text
    assert "BTC" in text
    assert "LONG" in text


def test_home_keyboard_has_all_primary_sections():
    assert callbacks(terminal_home_keyboard(sample_states())) == {
        "market", "signals", "risk", "journal", "analytics",
        "settings", "coins", "refresh", "more", "legend",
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
    assert "не будет придумывать размер позиции" in render_risk_page()
    assert "без автоторговли" in render_settings_page()
