import pytest

from trade_journal import (calculate_realized_r, parse_positive_price, calculate_realized_pnl,
                            classify_trade_price_state)


def test_parse_positive_price_accepts_decimal_comma():
    assert parse_positive_price("67 250,5") == 67250.5


def test_parse_positive_price_rejects_invalid_values():
    assert parse_positive_price("abc") is None
    assert parse_positive_price("-1") is None
    assert parse_positive_price("nan") is None


def test_long_realized_r_uses_original_stop_distance():
    assert calculate_realized_r("LONG", 100, 106, 98) == 3.0


def test_short_realized_r_uses_original_stop_distance():
    assert calculate_realized_r("SHORT", 100, 94, 102) == 3.0


def test_realized_r_returns_none_for_invalid_risk():
    assert calculate_realized_r("LONG", 100, 106, 100) is None
    assert calculate_realized_r("UNKNOWN", 100, 106, 98) is None



def test_long_realized_pnl_after_fees_and_funding():
    result = calculate_realized_pnl(
        "LONG", entry=100, exit_price=110, quantity=2, capital=1000,
        entry_fee_usd=0.2, exit_fee_usd=0.22, funding_fee_usd=0.1,
    )
    assert result.gross_pnl_usd == pytest.approx(20)
    assert result.net_pnl_usd == pytest.approx(19.48)
    assert result.pnl_pct_of_capital == pytest.approx(1.948)


def test_short_realized_pnl_and_funding_rebate():
    result = calculate_realized_pnl(
        "SHORT", entry=100, exit_price=95, quantity=3, capital=500,
        entry_fee_usd=0.1, exit_fee_usd=0.1, funding_fee_usd=-0.05,
    )
    assert result.gross_pnl_usd == pytest.approx(15)
    assert result.net_pnl_usd == pytest.approx(14.85)
    assert result.pnl_pct_of_capital == pytest.approx(2.97)


def test_realized_pnl_rejects_negative_trading_fee():
    with pytest.raises(ValueError):
        calculate_realized_pnl(
            "LONG", entry=100, exit_price=101, quantity=1, capital=1000,
            entry_fee_usd=-0.1,
        )



def test_live_trade_price_state_long_stop_target_and_warnings():
    assert classify_trade_price_state("LONG", 100, 95, 110, 94.9) == "STOP_HIT"
    assert classify_trade_price_state("LONG", 100, 95, 110, 110) == "TARGET_HIT"
    assert classify_trade_price_state("LONG", 100, 95, 110, 96) == "NEAR_STOP"
    assert classify_trade_price_state("LONG", 100, 95, 110, 108) == "NEAR_TARGET"
    assert classify_trade_price_state("LONG", 100, 95, 110, 103) == "CLEAR"


def test_live_trade_price_state_short_stop_target_and_warnings():
    assert classify_trade_price_state("SHORT", 100, 105, 90, 106) == "STOP_HIT"
    assert classify_trade_price_state("SHORT", 100, 105, 90, 89) == "TARGET_HIT"
    assert classify_trade_price_state("SHORT", 100, 105, 90, 104) == "NEAR_STOP"
    assert classify_trade_price_state("SHORT", 100, 105, 90, 92) == "NEAR_TARGET"
    assert classify_trade_price_state("SHORT", 100, 105, 90, 97) == "CLEAR"


def test_live_trade_price_state_rejects_invalid_geometry():
    with pytest.raises(ValueError):
        classify_trade_price_state("LONG", 100, 101, 110, 105)



def test_journal_outcome_separates_strategy_from_personal_trade():
    from trade_journal import format_journal_outcome

    rendered = format_journal_outcome(1.5, -0.5, -12.25, -1.2)
    assert "стратегия: +1.50R" in rendered
    assert "твой результат: -0.50R" in rendered
    assert "PnL -12.25 USDT (-1.20%)" in rendered


def test_journal_outcome_omits_missing_and_non_finite_values():
    from trade_journal import format_journal_outcome

    rendered = format_journal_outcome(float("nan"), None, None, None)
    assert rendered == ""
