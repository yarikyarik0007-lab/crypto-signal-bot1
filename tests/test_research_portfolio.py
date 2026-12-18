from research_portfolio import simulate_portfolio


def _trade(coin, entry_time, exit_time, *, entry=100.0, stop=102.0, net_r=2.94):
    return {
        "coin": coin,
        "entry_time": entry_time,
        "exit_time": exit_time,
        "entry": entry,
        "stop": stop,
        "r": net_r,
    }


def test_one_x_cap_skips_trade_that_five_x_can_fit():
    # 0.5% equity risk with a 0.1% stop implies 5x notional.
    trade = _trade("BTC", 1, 2, entry=100.0, stop=100.1, net_r=0.0)
    one_x = simulate_portfolio([trade], leverage_cap=1)
    five_x = simulate_portfolio([trade], leverage_cap=5)
    assert one_x["trades_skipped_margin"] == 1
    assert one_x["trades_closed"] == 0
    assert five_x["trades_closed"] == 1
    assert five_x["max_margin_used_pct_of_equity"] <= 100.0


def test_shared_equity_limits_concurrent_positions():
    trades = [
        _trade("BTC", 1, 10),
        _trade("ETH", 2, 11),
        _trade("SOL", 3, 12),
    ]
    result = simulate_portfolio(trades, leverage_cap=5, max_open_positions=2)
    assert result["trades_closed"] == 2
    assert result["trades_skipped_capacity"] == 1
    assert result["max_concurrent_positions_observed"] == 2


def test_higher_cost_stress_cannot_improve_result():
    trade = _trade("BTC", 1, 2, net_r=2.94)
    base = simulate_portfolio([trade], leverage_cap=3, fee_multiplier=1.0)
    stressed = simulate_portfolio([trade], leverage_cap=3, fee_multiplier=2.0)
    assert stressed["final_equity_usdt"] < base["final_equity_usdt"]


def test_leverage_is_a_cap_not_a_pnl_multiplier_when_one_x_fits():
    trades = [_trade("BTC", 1, 2), _trade("ETH", 3, 4)]
    one_x = simulate_portfolio(trades, leverage_cap=1)
    five_x = simulate_portfolio(trades, leverage_cap=5)
    assert one_x["trades_closed"] == five_x["trades_closed"] == 2
    assert one_x["final_equity_usdt"] == five_x["final_equity_usdt"]


def test_invalid_leverage_is_rejected():
    try:
        simulate_portfolio([], leverage_cap=20)
    except ValueError:
        return
    raise AssertionError("leverage above 5x must be rejected")
